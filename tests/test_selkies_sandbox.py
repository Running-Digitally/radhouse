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
        import re
        import subprocess
        import sys
        selkies_dir = Path(__file__).parents[1] / 'runtime/selkies'
        policy = json.loads((selkies_dir / 'radhouse-chromium-policy.json').read_text())
        self.assertEqual(policy, {
            'PasswordManagerEnabled': False,
            'PasswordManagerPasskeysEnabled': False,
            'PasswordSharingEnabled': False,
            'PasswordLeakDetectionEnabled': False,
            'AutofillAddressEnabled': False,
            'AutofillCreditCardEnabled': False,
            'BrowserSignin': 0,
            'SyncDisabled': True,
            'URLBlocklist': [
                'chrome://password-manager*',
                'chrome://settings/passwords*',
                'chrome://flags*',
                'file://*',
            ],
        })
        self.assertNotIn('CredentialsEnableService', policy)
        self.assertEqual(policy, s.MANAGED_POLICY)
        self.assertEqual(s.MANAGED_POLICY_PATHS, (
            Path('/etc/chromium/policies/managed/radhouse.json'),
            Path('/etc/opt/chrome_for_testing/policies/managed/radhouse.json'),
        ))
        dockerfile = (selkies_dir / 'Dockerfile').read_text()
        self.assertIn('/etc/chromium/policies/managed/radhouse.json', dockerfile)
        self.assertIn('/etc/opt/chrome_for_testing/policies/managed/radhouse.json', dockerfile)
        self.assertIn('SELKIES-LICENSE.txt /opt/selkies-web/SELKIES-LICENSE.txt', dockerfile)
        self.assertIn('chmod 0444', dockerfile)
        self.assertIn('TARGETARCH', dockerfile)
        self.assertIn('nvidia-ml-py', dockerfile)
        # Verify the Dockerfile pip check expression handles returncode==0 ("No broken requirements found.")
        # as well as skipped nvidia-ml-py, while still failing on other broken requirements.
        match = re.search(r'python -c "([^"]+pip[^"]+)"', dockerfile)
        self.assertIsNotNone(match)
        snippet = match.group(1)
        for rc, out, ok in (
            (0, 'No broken requirements found.\n', True),
            (1, 'selkies 1.0 requires nvidia-ml-py, which is not installed.\n', True),
            (1, 'selkies 1.0 requires broken-dep, which is not installed.\n', False),
        ):
            harness = (
                'import subprocess, types\n'
                f'subprocess.run = lambda *a, **k: types.SimpleNamespace(returncode={rc}, stdout={out!r}, stderr="")\n'
                + snippet
            )
            proc = subprocess.run([sys.executable, '-c', harness], capture_output=True, text=True)
            self.assertEqual(proc.returncode == 0, ok, (rc, out, proc.stderr))
        native_df = (selkies_dir / 'native-page-only.Dockerfile').read_text()
        self.assertIn('dpkg --print-architecture', native_df)
        self.assertIn('id=cargo-target-${TARGETARCH}', native_df)
        self.assertIn('aarch64-unknown-linux-gnu', native_df)
        self.assertIn('x86_64-unknown-linux-gnu', native_df)

    def test_chrome_arguments_remove_noop_flags_and_honor_env_override(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {'RADHOUSE_CHROMIUM_BIN': '/usr/bin/chromium'}):
            args = s.chrome_arguments(Path('/tmp/synthetic-profile'), 'http://127.0.0.1:3128', public_only=True)
        self.assertEqual(args[0], '/usr/bin/chromium')
        self.assertNotIn('--disable-save-password-bubble', args)
        self.assertNotIn('PasswordManager', s.DISABLED_FEATURES)
        self.assertIn('--disable-features=' + s.DISABLED_FEATURES, args)
        self.assertIn('--disable-sync', args)

    def test_seed_profile_preferences_hardens_permissions_bounds_and_refuses_symlinks(self):
        import json
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            profile = Path(tmp) / 'chrome-profile'
            profile.mkdir(mode=0o700)
            default = profile / 'Default'
            default.mkdir(mode=0o700)
            prefs = default / 'Preferences'
            prefs.write_text(json.dumps({
                'credentials_enable_service': True,
                'profile': {'password_manager_enabled': True, 'name': 'Radhouse'},
            }))
            prefs.chmod(0o600)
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
            # Group/world-readable Preferences must be refused.
            prefs_path.chmod(0o644)
            with self.assertRaisesRegex(RuntimeError, '^private_profile_required$'):
                s.seed_profile_preferences(profile)
            # Oversized Preferences must be refused cleanly.
            prefs_path.chmod(0o600)
            prefs_path.write_bytes(b' ' * (s.MAX_PREFERENCES_BYTES + 1))
            with self.assertRaisesRegex(RuntimeError, '^profile_preferences_too_large$'):
                s.seed_profile_preferences(profile)
            # Symlinked Preferences must be refused.
            outside = Path(tmp) / 'outside.json'
            outside.write_text('{}')
            outside.chmod(0o600)
            prefs_path.unlink()
            prefs_path.symlink_to(outside)
            with self.assertRaisesRegex(RuntimeError, '^private_profile_required$'):
                s.seed_profile_preferences(profile)

    def test_purge_login_data_and_launch_remove_password_db_and_stale_devtools_port(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        with TemporaryDirectory() as tmp:
            profile = Path(tmp) / 'chrome-profile'
            profile.mkdir(mode=0o700)
            default = profile / 'Default'
            default.mkdir(mode=0o700)
            for name in ('Login Data', 'Login Data-journal', 'Login Data-wal', 'Login Data For Account'):
                p = default / name
                p.write_bytes(b'sqlite-password-data')
                p.chmod(0o600)
            cookies = default / 'Cookies'
            cookies.write_bytes(b'keep-cookies')
            cookies.chmod(0o600)
            stale_port = profile / 'DevToolsActivePort'
            stale_port.write_text('9999\n/devtools/browser/' + 'a' * 36 + '\n')
            seen = {}
            class FakeProc:
                def poll(self):
                    return None
                def terminate(self):
                    pass
                def wait(self, timeout=None):
                    return 0
            def fake_popen(args, **kwargs):
                seen['port_existed'] = stale_port.exists()
                seen['login_files'] = [p.name for p in default.iterdir() if p.name.startswith('Login Data')]
                return FakeProc()
            with patch.object(s.subprocess, 'Popen', side_effect=fake_popen), \
                    patch.object(s, 'wait_ready', return_value='http://127.0.0.1:9222'):
                _, endpoint = s.launch(profile, env={})
            self.assertEqual(endpoint, 'http://127.0.0.1:9222')
            self.assertFalse(seen['port_existed'])
            self.assertEqual(seen['login_files'], [])
            self.assertEqual(cookies.read_bytes(), b'keep-cookies')
            # Symlinked Login Data inside Default must fail closed.
            outside = Path(tmp) / 'outside-db'
            outside.write_bytes(b'do-not-delete')
            (default / 'Login Data').symlink_to(outside)
            with self.assertRaisesRegex(RuntimeError, '^private_profile_required$'):
                s.purge_login_data(profile)
            self.assertTrue(outside.exists())

    def test_page_scheme_filter_blocks_internal_and_file_urls(self):
        for allowed in ('about:blank', 'https://example.org/', 'http://127.0.0.1:18081/page'):
            self.assertTrue(s.is_allowed_page_url(allowed), allowed)
        for blocked in (
            None,
            '',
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
        pages = [
            {'id': visible_id, 'url': 'https://example.org/shared'},
            {'id': hidden_id, 'url': 'https://private.example.org/bank'},
        ]
        async def rpc(ws, method, params=None):
            if method == s.FRAME_TREE:
                return {'frameTree': {'frame': {'id': 'frame-' + ws.url[-32:]}}}
            if method == 'Target.closeTarget':
                closed.append(params['targetId'])
                pages[:] = [p for p in pages if p['id'] != params['targetId']]
                return {'success': True}
            return {}
        async def targets(client, endpoint):
            return list(pages), set()
        async def isolated(ws, frame, expression):
            return frame.endswith(visible_id)
        endpoint = 'http://127.0.0.1:9123'
        with patch.dict('sys.modules', {'aiohttp': SimpleNamespace(ClientSession=lambda **k: Client('u'), ClientTimeout=lambda **k: None)}), \
                patch.object(s, '_browser_url', AsyncMock(return_value='ws://127.0.0.1:9123/devtools/browser/' + '0' * 36)), \
                patch.object(s, '_targets', side_effect=targets), \
                patch.object(s, '_rpc', side_effect=rpc), \
                patch.object(s, '_isolated_boolean', side_effect=isolated):
            self.assertEqual(await s.enforce_single_visible_tab(endpoint, close_unshared=True), visible_id)
            self.assertEqual(closed, [hidden_id])
            # Re-add hidden tab and check close_unshared=False refuses.
            pages.append({'id': hidden_id, 'url': 'https://private.example.org/bank'})
            with self.assertRaisesRegex(RuntimeError, '^unshared_tabs_present$'):
                await s.enforce_single_visible_tab(endpoint, close_unshared=False)
        # A beforeunload dialog that keeps a Private tab open even after closeTarget returns success must fail closed.
        sticky_pages = [
            {'id': visible_id, 'url': 'https://example.org/shared'},
            {'id': hidden_id, 'url': 'https://private.example.org/beforeunload'},
        ]
        async def sticky_rpc(ws, method, params=None):
            if method == s.FRAME_TREE:
                return {'frameTree': {'frame': {'id': 'frame-' + ws.url[-32:]}}}
            if method == 'Target.closeTarget':
                return {'success': True}
            return {}
        with patch.dict('sys.modules', {'aiohttp': SimpleNamespace(ClientSession=lambda **k: Client('u'), ClientTimeout=lambda **k: None)}), \
                patch.object(s, '_browser_url', AsyncMock(return_value='ws://127.0.0.1:9123/devtools/browser/' + '0' * 36)), \
                patch.object(s, '_targets', AsyncMock(return_value=(sticky_pages, set()))), \
                patch.object(s, '_rpc', side_effect=sticky_rpc), \
                patch.object(s, '_isolated_boolean', side_effect=isolated):
            with self.assertRaisesRegex(RuntimeError, '^tab_close_unconfirmed$'):
                await s.enforce_single_visible_tab(endpoint, close_unshared=True, close_attempts=3, close_interval=0.001)
        # Visible chrome://history or missing URL (None) must fail closed.
        for bad_pages in (
            [{'id': visible_id, 'url': 'chrome://history'}],
            [{'id': visible_id, 'url': None}],
            [{'id': visible_id}],
        ):
            with patch.dict('sys.modules', {'aiohttp': SimpleNamespace(ClientSession=lambda **k: Client('u'), ClientTimeout=lambda **k: None)}), \
                    patch.object(s, '_targets', AsyncMock(return_value=(bad_pages, set()))), \
                    patch.object(s, '_rpc', side_effect=sticky_rpc), \
                    patch.object(s, '_isolated_boolean', side_effect=isolated):
                with self.assertRaisesRegex(RuntimeError, '^forbidden_page_scheme$'):
                    await s.enforce_single_visible_tab(endpoint, close_unshared=True)
                with self.assertRaisesRegex(RuntimeError, '^forbidden_page_scheme$'):
                    await s.visible_target(endpoint)
