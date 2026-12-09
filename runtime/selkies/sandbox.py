"""Managed sandboxed Chrome launch. No automatic sandbox-disabling fallback."""
import asyncio
import errno
import json
import os
from pathlib import Path
import secrets
import shlex
import stat
import subprocess
import time
from urllib.parse import urlsplit

_DEFAULT_CHROME = '/opt/browser/chrome-linux64/chrome'
CHROME = os.environ.get('RADHOUSE_CHROMIUM_BIN') or _DEFAULT_CHROME
_INITIAL_CHROME = CHROME
# One fixed shared display: responsive page layout at 500 CSS pixels, rendered
# at 2x for readable phone pixels. Viewer resize remains disabled.
DISPLAY_WIDTH, DISPLAY_HEIGHT, DEVICE_SCALE = 1000, 1440, 2
DISPLAY_GEOMETRY = f'{DISPLAY_WIDTH}x{DISPLAY_HEIGHT}x24'
FRAME_TREE = 'Page.getFrameTree'
MANAGED_POLICY_PATHS = (
    Path('/etc/chromium/policies/managed/radhouse.json'),
    Path('/etc/opt/chrome_for_testing/policies/managed/radhouse.json'),
)
MANAGED_POLICY = {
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
}
DISABLED_FEATURES = 'AutofillServerCommunication'
MAX_PREFERENCES_BYTES = 4 * 1024 * 1024
ALLOWED_PAGE_SCHEMES = frozenset({'http', 'https'})


def chromium_binary():
    if CHROME != _INITIAL_CHROME:
        return CHROME
    return os.environ.get('RADHOUSE_CHROMIUM_BIN') or CHROME


def policy_file_path():
    return Path(__file__).with_name('radhouse-chromium-policy.json')


def is_allowed_page_url(url):
    """Allow only about:blank and public web HTTP(S) pages without userinfo."""
    if not isinstance(url, str) or not url or len(url) > 8192 or any(ord(c) < 32 for c in url):
        return False
    if url == 'about:blank':
        return True
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in ALLOWED_PAGE_SCHEMES or not parsed.hostname
                or parsed.username is not None or parsed.password is not None):
            return False
        parsed.port
    except ValueError:
        return False
    return True


def _require_private_dir(path):
    info = path.lstat()
    if path.is_symlink() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError('private_profile_required')


def _fsync_dir(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def purge_login_data(profile):
    """Remove any Chromium Login Data* SQLite artifacts so passwords never persist."""
    profile = Path(profile)
    _require_private_dir(profile)
    default_dir = profile / 'Default'
    if not (default_dir.exists() or default_dir.is_symlink()):
        return []
    _require_private_dir(default_dir)
    removed = []
    for entry in sorted(default_dir.iterdir()):
        if not entry.name.startswith('Login Data'):
            continue
        info = entry.lstat()
        if entry.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise RuntimeError('private_profile_required')
        entry.unlink(missing_ok=True)
        removed.append(entry.name)
    if removed:
        _fsync_dir(default_dir)
    return removed


def seed_profile_preferences(profile):
    """Disable Chromium password saving and autofill in Default/Preferences."""
    profile = Path(profile)
    _require_private_dir(profile)
    default_dir = profile / 'Default'
    default_dir.mkdir(mode=0o700, exist_ok=True)
    _require_private_dir(default_dir)
    prefs_path = default_dir / 'Preferences'
    prefs = {}
    try:
        read_fd = os.open(prefs_path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        read_fd = None
    except OSError as error:
        if error.errno in {errno.ELOOP, errno.EISDIR}:
            raise RuntimeError('private_profile_required') from None
        raise
    if read_fd is not None:
        try:
            with os.fdopen(read_fd, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise RuntimeError('private_profile_required')
                if info.st_size > MAX_PREFERENCES_BYTES:
                    raise RuntimeError('profile_preferences_too_large')
                raw = stream.read(MAX_PREFERENCES_BYTES + 1)
                if len(raw) > MAX_PREFERENCES_BYTES:
                    raise RuntimeError('profile_preferences_too_large')
        except RuntimeError:
            raise
        except OSError:
            raw = b''
        try:
            loaded = json.loads(raw.decode('utf-8'))
            if isinstance(loaded, dict):
                prefs = loaded
        except (ValueError, UnicodeError):
            prefs = {}
    prefs['credentials_enable_service'] = False
    prefs['credentials_enable_autosignin'] = False
    profile_section = prefs.get('profile')
    if not isinstance(profile_section, dict):
        profile_section = {}
        prefs['profile'] = profile_section
    profile_section['password_manager_enabled'] = False
    profile_section['password_manager_leak_detection'] = False
    autofill_section = prefs.get('autofill')
    if not isinstance(autofill_section, dict):
        autofill_section = {}
        prefs['autofill'] = autofill_section
    autofill_section['profile_enabled'] = False
    autofill_section['credit_card_enabled'] = False
    temporary = default_dir / f'Preferences.tmp.{secrets.token_hex(8)}'
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(prefs, stream, separators=(',', ':'), sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, prefs_path)
        _fsync_dir(default_dir)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return prefs_path


def chrome_arguments(profile, proxy=None, *, start_url=None, public_only=False):
    args = [chromium_binary(), '--disable-extensions', '--no-first-run', '--no-default-browser-check',
        '--disable-background-networking', '--disable-component-update', '--disable-sync',
        '--disable-breakpad', '--disable-infobars', '--password-store=basic', '--use-mock-keychain',
        f'--disable-features={DISABLED_FEATURES}',
        '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0',
        '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
        f'--window-size={DISPLAY_WIDTH//DEVICE_SCALE},{DISPLAY_HEIGHT//DEVICE_SCALE}',
        '--window-position=0,0', f'--force-device-scale-factor={DEVICE_SCALE}',
        '--user-data-dir='+str(profile)]
    if public_only and not proxy:
        raise ValueError('public_browser_proxy_required')
    if proxy:
        p = urlsplit(proxy)
        if p.scheme != 'http' or not p.hostname or not p.port or p.username or p.password or p.path not in ('', '/') or p.query or p.fragment:
            raise ValueError('invalid_review_proxy')
        args += ['--proxy-server='+proxy,
            '--proxy-bypass-list=<-loopback>' if public_only else '--proxy-bypass-list=<-loopback>;127.0.0.1:18081']
        if public_only:
            args.append('--disable-quic')
    if start_url is None:
        start_url = "about:blank" if public_only else "http://127.0.0.1:18081/"
    args.append(start_url)
    return args


def launch(profile, env, proxy=None, *, start_url="http://127.0.0.1:18081/"):
    profile = Path(profile)
    profile.mkdir(mode=0o700, exist_ok=True)
    seed_profile_preferences(profile)
    purge_login_data(profile)
    (profile / 'DevToolsActivePort').unlink(missing_ok=True)
    child = subprocess.Popen(chrome_arguments(profile, proxy, start_url=start_url), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        return child, wait_ready(child, profile)
    except BaseException:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=5)
        raise


def wait_ready(child, profile):
    port_file = profile / 'DevToolsActivePort'
    for _ in range(200):
        if child.poll() is not None:
            raise RuntimeError('sandboxed_chrome_launch_refused')
        if port_file.is_file():
            port = int(port_file.read_text().splitlines()[0])
            if not 1 <= port <= 65535:
                raise RuntimeError('debug_port_invalid')
            return f'http://127.0.0.1:{port}'
        time.sleep(.05)
    raise RuntimeError('sandboxed_chrome_not_ready')


def verify(browser_pid, proc=Path('/proc'), *, require_namespaces=True):
    """Owned renderer proof: nested user/PID/network namespaces and BPF filter.

    Chrome rewrites renderer argv into one cmdline field. Parse that field for
    role/flags only; never retain page URLs or whole process command lines.
    """
    parent = proc / str(browser_pid)
    def status(p):
        return {key: value for line in (p/'status').read_text().splitlines() if ':' in line
                for key, value in [line.split(':', 1)]}
    main = status(parent)
    parent_ns = {n: os.readlink(parent/'ns'/n) for n in ('user', 'pid', 'net')}
    parent_filters = int(main.get('Seccomp_filters', '0'))
    renderers = []
    for p in proc.glob('[0-9]*'):
        try:
            raw = (p/'cmdline').read_bytes().replace(b'\x00', b' ').decode()
            args = shlex.split(raw)
            if not args or args[0] != chromium_binary() or '--type=renderer' not in args:
                continue
            ancestor = int(s0['PPid'].strip()) if (s0 := status(p)) else 0
            for _ in range(12):
                if ancestor in {0, 1, browser_pid}:
                    break
                ancestor = int(status(proc/str(ancestor))['PPid'].strip())
            if ancestor != browser_pid:
                continue
            if any(a in {'--no-sandbox', '--disable-seccomp-filter-sandbox', '--disable-namespace-sandbox'} for a in args):
                raise RuntimeError('renderer_sandbox_disabled')
            s = status(p)
            uid = int(s['Uid'].split()[0])
            nested = {n: os.readlink(p/'ns'/n) != parent_ns[n] for n in parent_ns} if require_namespaces else {}
            pid_depth = len(s.get('NSpid', '').split()) > len(main.get('NSpid', '').split())
            filters = int(s.get('Seccomp_filters', '0'))
            if uid == 0 or s.get('NoNewPrivs', '').strip() != '1' or s.get('Seccomp', '').strip() != '2' or filters <= parent_filters or not pid_depth or (require_namespaces and not all(nested.values())) or int(main.get('CapEff', '0'), 16):
                raise RuntimeError('renderer_sandbox_unconfirmed')
            renderers.append({'uid':uid, 'nested_namespaces':nested, 'nested_pid_namespace':pid_depth, 'seccomp_filters':filters})
        except (FileNotFoundError, ProcessLookupError):
            continue
    if not renderers:
        raise RuntimeError('renderer_sandbox_missing')
    return {'enabled':True, 'proof_level':'user_pid_net_namespaces_and_bpf' if require_namespaces else 'pid_namespace_and_bpf', 'renderer_count':len(renderers),
        'parent_seccomp_filters':parent_filters, 'renderers':renderers}


async def _rpc(ws, method, params=None, *, timeout=8):
    # ClientSession's HTTP timeout does not bound WebSocket receives. A crashed
    # renderer or unrelated events must not hold the human handback lock forever.
    async with asyncio.timeout(timeout):
        await ws.send_json({'id':1, 'method':method, 'params':params or {}})
        while True:
            reply = await ws.receive_json()
            if reply.get('id') == 1:
                if 'error' in reply or 'result' not in reply:
                    raise RuntimeError('page_check_unconfirmed')
                return reply['result']


def _target_url(endpoint, target):
    import re
    if not isinstance(target, str) or not re.fullmatch('[A-Fa-f0-9]{32}', target):
        raise RuntimeError('page_check_unconfirmed')
    return f'ws://127.0.0.1:{urlsplit(endpoint).port}/devtools/page/{target}'


async def _isolated_boolean(ws, frame, expression):
    world = await _rpc(ws, 'Page.createIsolatedWorld',
        {'frameId':frame, 'worldName':'radhouse-private-page-check'})
    context = world.get('executionContextId')
    if type(context) is not int:
        raise RuntimeError('page_check_unconfirmed')
    value = await _rpc(ws, 'Runtime.evaluate', {'expression':expression,
        'contextId':context, 'returnByValue':True})
    result = value.get('result', {}).get('value')
    if 'exceptionDetails' in value or type(result) is not bool:
        raise RuntimeError('page_check_unconfirmed')
    return result


def _http_endpoint(endpoint):
    value = urlsplit(endpoint)
    if value.scheme not in {'http', 'ws'} or value.hostname != '127.0.0.1' or not value.port:
        raise RuntimeError('browser_endpoint_unconfirmed')
    return f'http://127.0.0.1:{value.port}'


async def _browser_url(client, endpoint):
    async with client.get(_http_endpoint(endpoint)+'/json/version') as response:
        response.raise_for_status()
        version = await response.json()
    import re
    path = urlsplit(version['webSocketDebuggerUrl']).path
    if not re.fullmatch(r'/devtools/browser/[A-Fa-f0-9-]{36}', path):
        raise RuntimeError('browser_endpoint_unconfirmed')
    return f'ws://127.0.0.1:{urlsplit(endpoint).port}'+path


async def notify_memory_pressure(endpoint):
    # Fixed maintenance only: no heap snapshots, page values, input or agent API.
    from aiohttp import ClientSession, ClientTimeout
    async with asyncio.timeout(8), ClientSession(timeout=ClientTimeout(total=8)) as client:
        async with client.ws_connect(await _browser_url(client, endpoint)) as ws:
            await _rpc(ws, 'Memory.simulatePressureNotification', {'level':'critical'})
        # A browser pressure notification alone need not reclaim renderer Blob
        # wrappers promptly. Ask each owned page to collect unreachable objects;
        # otherwise completed high-speed transfers can OOM a cgroup-sized VM.
        # Do not enable a profiler or retrieve objects, content or response bodies.
        pages, _ = await _targets(client, endpoint)
        for page in pages:
            async with client.ws_connect(_target_url(endpoint, page.get('id'))) as ws:
                await _rpc(ws, 'HeapProfiler.collectGarbage')


async def _targets(client, endpoint):
    async with client.get(_http_endpoint(endpoint)+'/json/list') as response:
        response.raise_for_status()
        targets = await response.json()
    pages = [p for p in targets if p.get('type') == 'page']
    # /json/list omits OOP iframe targets in current Chrome.
    async with client.ws_connect(await _browser_url(client, endpoint)) as ws:
        all_targets = await _rpc(ws, 'Target.getTargets')
    frames = {p['targetId'] for p in all_targets['targetInfos'] if p.get('type') == 'iframe'}
    if not 1 <= len(pages) <= 16 or len(frames) > 64:
        raise RuntimeError('page_check_unconfirmed')
    return pages, frames


async def visible_target(endpoint):
    """An isolated world prevents a site's getters from spoofing visibility."""
    from aiohttp import ClientSession, ClientTimeout
    async with asyncio.timeout(8), ClientSession(timeout=ClientTimeout(total=8)) as client:
        pages, _ = await _targets(client, endpoint)
        visible = []
        for page in pages:
            target = page.get('id')
            async with client.ws_connect(_target_url(endpoint, target)) as ws:
                tree = await _rpc(ws, FRAME_TREE)
                frame = tree['frameTree']['frame']['id']
                if await _isolated_boolean(ws, frame, "document.visibilityState === 'visible'"):
                    visible.append(page)
        if len(visible) != 1:
            raise RuntimeError('visible_page_unconfirmed')
        page = visible[0]
        if not is_allowed_page_url(page.get('url')):
            raise RuntimeError('forbidden_page_scheme')
        return page.get('id')


async def enforce_single_visible_tab(endpoint, *, close_unshared=True, close_attempts=20, close_interval=0.05):
    """Verify the visible tab uses an allowed scheme and close unshared tabs."""
    from aiohttp import ClientSession, ClientTimeout
    async with asyncio.timeout(8), ClientSession(timeout=ClientTimeout(total=8)) as client:
        pages, _ = await _targets(client, endpoint)
        visible = []
        for page in pages:
            target = page.get('id')
            async with client.ws_connect(_target_url(endpoint, target)) as ws:
                tree = await _rpc(ws, FRAME_TREE)
                frame = tree['frameTree']['frame']['id']
                if await _isolated_boolean(ws, frame, "document.visibilityState === 'visible'"):
                    visible.append(page)
        if len(visible) != 1:
            raise RuntimeError('visible_page_unconfirmed')
        chosen = visible[0]
        if not is_allowed_page_url(chosen.get('url')):
            raise RuntimeError('forbidden_page_scheme')
        chosen_id = chosen.get('id')
        others = [p.get('id') for p in pages if p.get('id') != chosen_id]
        if others:
            if not close_unshared:
                raise RuntimeError('unshared_tabs_present')
            async with client.ws_connect(await _browser_url(client, endpoint)) as ws:
                for target_id in others:
                    _target_url(endpoint, target_id)
                    result = await _rpc(ws, 'Target.closeTarget', {'targetId': target_id})
                    if result.get('success') is not True:
                        raise RuntimeError('tab_close_unconfirmed')
            for attempt in range(max(1, close_attempts)):
                remaining, _ = await _targets(client, endpoint)
                if [p.get('id') for p in remaining] == [chosen_id]:
                    if not is_allowed_page_url(remaining[0].get('url')):
                        raise RuntimeError('forbidden_page_scheme')
                    return chosen_id
                if attempt + 1 < max(1, close_attempts):
                    await asyncio.sleep(close_interval)
            raise RuntimeError('tab_close_unconfirmed')
        return chosen_id


_SENSITIVE = r"""(() => {
    function sensitive(root) {
        for (const e of root.querySelectorAll('input')) {
            const tokens = e.autocomplete.toLowerCase().split(/\s+/);
            if ((e.type === 'password' || tokens.includes('one-time-code')) && e.value) return true;
        }
        for (const e of root.querySelectorAll('*')) {
            if (e.shadowRoot && sensitive(e.shadowRoot)) return true;
        }
        return false;
    }
    return sensitive(document);
})()"""


async def sensitive_clear(endpoint, target):
    """Return booleans only, including child/OOP frames and open shadow roots.

    The page's main-world querySelectorAll/value hooks cannot override these
    checks. Missing frames, detached contexts and protocol errors fail closed.
    """
    from aiohttp import ClientSession, ClientTimeout
    async with asyncio.timeout(8), ClientSession(timeout=ClientTimeout(total=8)) as client:
        pages, oop_frames = await _targets(client, endpoint)
        if target not in {p.get('id') for p in pages}:
            raise RuntimeError('page_check_unconfirmed')
        from contextlib import AsyncExitStack
        async with AsyncExitStack() as stack:
            sockets = {}
            async def connection(owner):
                if owner not in sockets:
                    sockets[owner] = await stack.enter_async_context(
                        client.ws_connect(_target_url(endpoint, owner)))
                return sockets[owner]
            ws = await connection(target)
            tree = await _rpc(ws, FRAME_TREE)
            pending = [(tree['frameTree'], target)]
            # Page.getFrameTree omits OOP children too. Each OOP root carries
            # its real parentId; join only descendants of the selected page.
            children_by_parent = {}
            for frame in oop_frames:
                peer = await connection(frame)
                child_tree = (await _rpc(peer, FRAME_TREE))['frameTree']
                if child_tree['frame']['id'] != frame or not child_tree['frame'].get('parentId'):
                    raise RuntimeError('page_check_unconfirmed')
                children_by_parent.setdefault(child_tree['frame']['parentId'], []).append((child_tree, frame))
            seen = set()
            while pending:
                node, inherited = pending.pop()
                frame = node['frame']['id']
                if frame in seen:
                    continue
                seen.add(frame)
                if len(seen) > 64:
                    raise RuntimeError('page_check_unconfirmed')
                owner = frame if frame in oop_frames else inherited
                peer = await connection(owner)
                if await _isolated_boolean(peer, frame, _SENSITIVE):
                    return False
                children = list(node.get('childFrames', []))
                if owner != inherited:
                    child_tree = await _rpc(peer, FRAME_TREE)
                    children.extend(child_tree['frameTree'].get('childFrames', []))
                pending.extend((child, owner) for child in children)
                pending.extend(children_by_parent.get(frame, []))
        return True
