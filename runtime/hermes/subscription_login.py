"""Display native Hermes authorization prompts without forwarding a terminal.

Hermes owns all network exchanges, provider state, credential storage and
refresh. No HTTP client or listener is added here. The owner can return one
Google loopback URL to the exact process that originated the request.
"""

import asyncio
from contextlib import suppress
import errno
import hmac
import os
import re
import tty
from urllib.parse import parse_qsl, urlencode, urlsplit


PROVIDERS = {"google-ultra": "google-ai-ultra", "grok": "xai-oauth",
             "nous": "nous", "copilot": "copilot"}
_PAGES = {
    "nous": {"portal.nousresearch.com"},
    "grok": {"accounts.x.ai", "auth.x.ai"},
    "copilot": {"github.com"},
}
_ADDED = {
    "google-ultra": "Signed in to Google AI Ultra plan",
    "nous": "Saved nous OAuth device-code credentials:",
    "grok": "Added xai-oauth OAuth credential #",
    "copilot": "Added copilot credential #",
}
_SCOPES = {"openid", "email", "profile",
           "https://www.googleapis.com/auth/generative-language.peruserquota"}
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_OPAQUE = re.compile(r"[A-Za-z0-9_-]{43}")


def _parts(raw):
    if (not isinstance(raw, str) or len(raw) > 4096 or not re.fullmatch(r"[!-~]+", raw)
            or "\\" in raw or "#" in raw or re.search(r"%(?![0-9a-fA-F]{2})", raw)):
        raise ValueError("invalid_link")
    url = urlsplit(raw)
    pairs = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True,
                      max_num_fields=14, errors="strict")
    params = dict(pairs)
    if len(params) != len(pairs) or any(not k.isprintable() or not v.isprintable() for k, v in pairs):
        raise ValueError("invalid_parameters")
    return url, params


def _google_request(raw):
    url, values = _parts(raw)
    if (url.scheme != "https" or url.netloc != "accounts.google.com"
            or url.path != "/o/oauth2/v2/auth"
            or set(values) != {"client_id", "response_type", "scope", "redirect_uri", "state",
                               "code_challenge", "code_challenge_method", "nonce"}
            or not re.fullmatch(r"[A-Za-z0-9_-]+\.apps\.googleusercontent\.com", values["client_id"])
            or values["response_type"] != "code" or values["code_challenge_method"] != "S256"
            or not all(_OPAQUE.fullmatch(values[key]) for key in ("nonce", "state", "code_challenge"))
            or set(values["scope"].split()) != _SCOPES):
        raise ValueError("invalid_google_prompt")
    redirect = values["redirect_uri"]
    if (not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{3,4}/oauth2callback", redirect)
            or urlsplit(redirect).port < 1024):
        raise ValueError("invalid_redirect")
    return redirect, values["state"]


def _callback(raw, redirect, state):
    _, values = _parts(raw)
    code = values.get("code", "")
    if (not raw.startswith(redirect + "?") or "error" in values
            or not hmac.compare_digest(values.get("state", ""), state)
            or not re.fullmatch(r"[A-Za-z0-9_.~+/=-]{1,2048}", code)):
        raise ValueError("invalid_google_callback")
    # Only the answer and its binding reach the native callback reader.
    return redirect + "?" + urlencode({"code": code, "state": state})


def _device(name, raw, code):
    url, values = _parts(raw)
    if (url.scheme != "https" or url.netloc not in _PAGES[name]
            or not re.fullmatch(r"[a-zA-Z0-9-]{4,24}", code)):
        raise ValueError("invalid_device_prompt")
    if name == "copilot":
        if raw != "https://github.com/login/device":
            raise ValueError("invalid_copilot_prompt")
    elif (not re.fullmatch(r"/(?:oauth2?/)?(?:activate|device|verify|device/verify)/?", url.path)
          or len(values) > 1 or set(values) - {"code", "user_code", "userCode"}
          or any(v != code for v in values.values())):
        raise ValueError("invalid_device_url")
    return {"url": raw, "code": code}


async def _lines(fd):
    """Read a private PTY without echoing, buffering indefinitely or logging output."""
    loop = asyncio.get_running_loop()
    budget = 131072
    pending = bytearray()
    while budget > 0:
        ready = asyncio.Event()
        loop.add_reader(fd, ready.set)
        try:
            await ready.wait()
            try:
                block = os.read(fd, 4096)
            except OSError as exc:
                if exc.errno != errno.EIO:  # Linux PTY slave closed.
                    raise
                block = b""
        finally:
            loop.remove_reader(fd)
        if not block:
            return
        budget -= len(block)
        pending.extend(block)
        while b"\n" in pending:
            row, _, pending = pending.partition(b"\n")
            yield _ANSI.sub("", row.decode("utf-8", "replace")).strip()
        if len(pending) > 8192:
            break
    raise ValueError("unexpected_hermes_output")


async def _read_callback(proc, receive):
    # The connection host supplies its single-use Future. An async reader is
    # also supported for standalone callers.
    answer = asyncio.ensure_future(receive())
    exit_status = asyncio.create_task(proc.wait())
    try:
        await asyncio.wait([answer, exit_status], return_when=asyncio.FIRST_COMPLETED)
        if exit_status.done():
            raise ValueError("login_ended")
        return answer.result()
    finally:
        answer.cancel()
        exit_status.cancel()
        await asyncio.gather(answer, exit_status, return_exceptions=True)


async def _prompt(name, proc, master, emit, receive):
    url_prefix, code_prefix = (("Open this URL in your browser: ", "Enter this code: ")
                               if name == "copilot" else ("1. Open: ", "2. If prompted, enter code: "))
    url = None
    issued = saved = False
    if name == "nous":
        # Decline import of any shared account. EOF at this prompt means yes.
        os.write(master, b"n\n")
    async for line in _lines(master):
        if name == "google-ultra" and line.startswith("https://accounts.google.com/"):
            if issued:
                raise ValueError("duplicate_prompt")
            redirect, state = _google_request(line)
            issued = True
            emit({"url": line, "callback": True})
            supplied = await _read_callback(proc, receive)
            payload = (_callback(supplied, redirect, state) + "\n").encode("ascii")
            if os.write(master, payload) != len(payload):
                raise ValueError("callback_failed")
        elif name != "google-ultra" and line.startswith(url_prefix):
            if url:
                raise ValueError("duplicate_prompt")
            url = line[len(url_prefix):]
        elif name != "google-ultra" and line.startswith(code_prefix):
            if not url or issued:
                raise ValueError("unexpected_device_code")
            issued = True
            emit(_device(name, url, line[len(code_prefix):]))
        elif issued and line.startswith(_ADDED[name]):
            saved = True
    # Some provider plugins return 0 for user cancellation too.
    if await proc.wait() != 0 or not saved:
        raise ValueError("credential_not_saved")


async def login(name, args, emit, receive):
    """Run the fixed OAuth command. Caller owns timeout, authorization and binding."""
    if name not in PROVIDERS:
        raise ValueError("unknown_subscription")
    expected = ["hermes", "auth", "add", PROVIDERS[name], "--type", "oauth",
                "--label", "radhouse", "--no-browser"]
    if name in ("nous", "grok"):
        expected.extend(["--priority", "0"])
    if args != expected:
        raise ValueError("invalid_subscription_command")
    # The Google plugin only accepts callback paste from a TTY. The Copilot
    # plugin needs both stdin and stdout to be terminals for device sign-in.
    master, slave = os.openpty()
    proc = None
    try:
        tty.setraw(slave)
        os.set_blocking(master, False)
        proc = await asyncio.create_subprocess_exec(
            *expected, stdin=slave, stdout=slave, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True, env={**os.environ, "PYTHONUNBUFFERED": "1", "NO_COLOR": "1"})
        os.close(slave)
        slave = -1
        await _prompt(name, proc, master, emit, receive)
    except Exception:
        # The worker may surface a generic failure. Never propagate raw provider data.
        raise ValueError("subscription_login_failed") from None
    finally:
        if slave != -1:
            os.close(slave)
        os.close(master)
        if proc is not None and proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
