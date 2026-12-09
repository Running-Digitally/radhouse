import asyncio
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('review_sandbox', Path(__file__).parents[1]/'runtime/selkies/sandbox.py')
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)


class RpcTests(unittest.IsolatedAsyncioTestCase):
    async def test_unrelated_events_do_not_replace_matching_result(self):
        class Socket:
            replies = iter([{'method':'Page.frameAttached'}, {'id':1,'result':{'accepted':True}}])
            async def send_json(self, value):
                self.sent = value
            async def receive_json(self):
                return next(self.replies)
        ws = Socket()
        self.assertEqual(await s._rpc(ws, 'Page.getFrameTree'), {'accepted':True})
        self.assertEqual(ws.sent, {'id':1,'method':'Page.getFrameTree','params':{}})

    async def test_protocol_error_does_not_echo_private_error_contents(self):
        class Socket:
            async def send_json(self, value):
                pass
            async def receive_json(self):
                return {'id':1,'error':{'message':'synthetic private protocol detail'}}
        with self.assertRaisesRegex(RuntimeError, '^page_check_unconfirmed$'):
            await s._rpc(Socket(), 'Page.getFrameTree')

    async def test_dead_renderer_cannot_leave_receive_waiting_forever(self):
        class Socket:
            async def send_json(self, value):
                pass
            async def receive_json(self):
                await asyncio.Future()
        async def bounded():
            with self.assertRaises(TimeoutError):
                await s._rpc(Socket(), 'Page.getFrameTree', timeout=.01)
        # An outer timeout must fail the test, not satisfy the expected error.
        await asyncio.wait_for(bounded(), .2)

    async def test_event_stream_does_not_restart_the_total_rpc_deadline(self):
        class Socket:
            async def send_json(self, value):
                pass
            async def receive_json(self):
                await asyncio.sleep(0)
                return {'method':'Page.frameAttached'}
        async def bounded():
            with self.assertRaises(TimeoutError):
                await s._rpc(Socket(), 'Page.getFrameTree', timeout=.01)
        # An outer timeout must fail the test, not satisfy the expected error.
        await asyncio.wait_for(bounded(), .2)


class MemoryMaintenanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_pressure_collects_each_page_without_reading_page_or_heap_contents(self):
        from unittest.mock import AsyncMock, patch
        from types import SimpleNamespace
        calls = []
        class Socket:
            def __init__(self, url):
                self.url = url
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
        class Client(Socket):
            def ws_connect(self, url):
                return Socket(url)
        async def rpc(ws, method, params=None):
            calls.append((ws.url, method, params))
            return {}
        endpoint = 'http://127.0.0.1:9123'
        pages = [{'id':'A'*32}, {'id':'B'*32}]
        with patch.dict('sys.modules', {'aiohttp':SimpleNamespace(ClientSession=lambda **k:Client('unused'), ClientTimeout=lambda **k:None)}), \
                patch.object(s, '_browser_url', AsyncMock(return_value='browser')), \
                patch.object(s, '_targets', AsyncMock(return_value=(pages, set()))), \
                patch.object(s, '_rpc', side_effect=rpc):
            await s.notify_memory_pressure(endpoint)
        self.assertEqual(calls, [
            ('browser', 'Memory.simulatePressureNotification', {'level':'critical'}),
            (s._target_url(endpoint, 'A'*32), 'HeapProfiler.collectGarbage', None),
            (s._target_url(endpoint, 'B'*32), 'HeapProfiler.collectGarbage', None)])

    async def test_untrusted_target_id_cannot_redirect_maintenance_socket(self):
        from unittest.mock import AsyncMock, patch
        from types import SimpleNamespace
        class Client:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            def ws_connect(self, url):
                return self
        with patch.dict('sys.modules', {'aiohttp':SimpleNamespace(ClientSession=lambda **k:Client(), ClientTimeout=lambda **k:None)}), \
                patch.object(s, '_browser_url', AsyncMock(return_value='browser')), \
                patch.object(s, '_targets', AsyncMock(return_value=([{'id':'../other'}], set()))), \
                patch.object(s, '_rpc', AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, '^page_check_unconfirmed$'):
                await s.notify_memory_pressure('http://127.0.0.1:9123')


class PasswordPolicyAndTabGuardTests(unittest.IsolatedAsyncioTestCase):
    def test_managed_policy_file_and_dockerfiles_disable_password_store_and_support_multiarch(self):
        import json
        selkies_dir = Path(__file__).parents[1] / 'runtime/selkies'
        policy = json.loads((selkies_dir / 'radhouse-chromium-policy.json').read_text())
        self.assertEqual(policy, {
            'PasswordManagerEnabled': False,
            'CredentialsEnableService': False,
            'PasswordLeakDetectionEnabled': False,
            'AutofillAddressEnabled': False,
            'AutofillCreditCardEnabled': False,
            'SyncDisabled': True,
        })
        dockerfile = (selkies_dir / 'Dockerfile').read_text()
        self.assertIn('/etc/chromium/policies/managed/radhouse.json', dockerfile)
        self.assertIn('/etc/opt/chrome/policies/managed/radhouse.json', dockerfile)
        self.assertIn('chmod 0444', dockerfile)
        self.assertIn('TARGETARCH', dockerfile)
        self.assertIn('nvidia-ml-py', dockerfile)
        native_df = (selkies_dir / 'native-page-only.Dockerfile').read_text()
        self.assertIn('aarch64-unknown-linux-gnu', native_df)
        self.assertIn('x86_64-unknown-linux-gnu', native_df)

    def test_chrome_arguments_disable_password_manager_and_honor_env_override(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {'RADHOUSE_CHROMIUM_BIN': '/usr/bin/chromium'}):
            args = s.chrome_arguments(Path('/tmp/synthetic-profile'), 'http://127.0.0.1:3128', public_only=True)
        self.assertEqual(args[0], '/usr/bin/chromium')
        self.assertIn('--disable-save-password-bubble', args)
        self.assertIn('--disable-features=' + s.DISABLED_FEATURES, args)
        self.assertIn('--disable-sync', args)

    def test_seed_profile_preferences_disables_password_saving_and_refuses_symlinks(self):
        import json
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            profile = Path(tmp) / 'chrome-profile'
            profile.mkdir(mode=0o700)
            default = profile / 'Default'
            default.mkdir(mode=0o700)
            (default / 'Preferences').write_text(json.dumps({
                'credentials_enable_service': True,
                'profile': {'password_manager_enabled': True, 'name': 'Radhouse'},
            }))
            prefs_path = s.seed_profile_preferences(profile)
            data = json.loads(prefs_path.read_text())
            self.assertFalse(data['credentials_enable_service'])
            self.assertFalse(data['credentials_enable_autosignin'])
            self.assertFalse(data['profile']['password_manager_enabled'])
            self.assertFalse(data['profile']['password_manager_leak_detection'])
            self.assertEqual(data['profile']['name'], 'Radhouse')
            self.assertFalse(data['autofill']['profile_enabled'])
            self.assertFalse(data['autofill']['credit_card_enabled'])
            self.assertEqual(prefs_path.stat().st_mode & 0o777, 0o600)
            # Symlinked Preferences must be refused.
            outside = Path(tmp) / 'outside.json'
            outside.write_text('{}')
            prefs_path.unlink()
            prefs_path.symlink_to(outside)
            with self.assertRaisesRegex(RuntimeError, '^private_profile_required$'):
                s.seed_profile_preferences(profile)

    def test_page_scheme_filter_blocks_internal_and_file_urls(self):
        for allowed in ('about:blank', 'https://example.org/', 'http://127.0.0.1:18081/page'):
            self.assertTrue(s.is_allowed_page_url(allowed), allowed)
        for blocked in (
            'chrome://history',
            'chrome://settings/passwords',
            'chrome://password-manager/passwords',
            'file:///etc/passwd',
            'devtools://devtools/bundled/inspector.html',
            'view-source:https://example.org/',
            'javascript:alert(1)',
            'data:text/html,hi',
            'https://user:pass@example.org/',
        ):
            self.assertFalse(s.is_allowed_page_url(blocked), blocked)

    async def test_enforce_single_visible_tab_closes_unshared_tabs_and_blocks_chrome_history(self):
        from unittest.mock import AsyncMock, patch
        from types import SimpleNamespace
        closed = []
        class Socket:
            def __init__(self, url):
                self.url = url
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
        class Client(Socket):
            def ws_connect(self, url):
                return Socket(url)
        visible_id, hidden_id = 'A' * 32, 'B' * 32
        async def rpc(ws, method, params=None):
            if method == s.FRAME_TREE:
                return {'frameTree': {'frame': {'id': 'frame-' + ws.url[-32:]}}}
            if method == 'Target.closeTarget':
                closed.append(params['targetId'])
                return {'success': True}
            return {}
        async def isolated(ws, frame, expression):
            return frame.endswith(visible_id)
        endpoint = 'http://127.0.0.1:9123'
        pages = [
            {'id': visible_id, 'url': 'https://example.org/shared'},
            {'id': hidden_id, 'url': 'https://private.example.org/bank'},
        ]
        with patch.dict('sys.modules', {'aiohttp': SimpleNamespace(ClientSession=lambda **k: Client('u'), ClientTimeout=lambda **k: None)}), \
                patch.object(s, '_browser_url', AsyncMock(return_value='ws://127.0.0.1:9123/devtools/browser/' + '0' * 36)), \
                patch.object(s, '_targets', AsyncMock(return_value=(pages, set()))), \
                patch.object(s, '_rpc', side_effect=rpc), \
                patch.object(s, '_isolated_boolean', side_effect=isolated):
            self.assertEqual(await s.enforce_single_visible_tab(endpoint, close_unshared=True), visible_id)
            self.assertEqual(closed, [hidden_id])
            with self.assertRaisesRegex(RuntimeError, '^unshared_tabs_present$'):
                await s.enforce_single_visible_tab(endpoint, close_unshared=False)
        # Visible chrome://history tab must fail closed.
        forbidden_pages = [{'id': visible_id, 'url': 'chrome://history'}]
        with patch.dict('sys.modules', {'aiohttp': SimpleNamespace(ClientSession=lambda **k: Client('u'), ClientTimeout=lambda **k: None)}), \
                patch.object(s, '_targets', AsyncMock(return_value=(forbidden_pages, set()))), \
                patch.object(s, '_rpc', side_effect=rpc), \
                patch.object(s, '_isolated_boolean', side_effect=isolated):
            with self.assertRaisesRegex(RuntimeError, '^forbidden_page_scheme$'):
                await s.enforce_single_visible_tab(endpoint, close_unshared=True)
            with self.assertRaisesRegex(RuntimeError, '^forbidden_page_scheme$'):
                await s.visible_target(endpoint)
