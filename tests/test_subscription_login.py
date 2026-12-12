"""Exercise live terminal I/O with a synthetic process and no provider network."""

import asyncio
import os
import sys
from urllib.parse import urlencode

import pytest

from runtime.hermes import providers, subscription_login as login


REDIRECT = "http://127.0.0.1:43817/oauth2callback"
STATE = "s" * 43
GOOGLE = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
    "client_id": "123-fixture.apps.googleusercontent.com",
    "scope": "openid email profile https://www.googleapis.com/auth/generative-language.peruserquota",
    "state": STATE,
    "nonce": "n" * 43,
    "response_type": "code",
    "redirect_uri": REDIRECT,
    "code_challenge": "c" * 43,
    "code_challenge_method": "S256",
})
CALLBACK = REDIRECT + "?code=4%2Fsynthetic-grant&state=" + STATE
DEVICE = {
    "nous": "https://portal.nousresearch.com/device?user_code=ABCD-5678",
    "grok": "https://accounts.x.ai/oauth2/device?user_code=ABCD-5678",
    "copilot": "https://github.com/login/device",
}


def command(name):
    return providers.auth_command(providers.CONNECTIONS[name].provider)


def child(monkeypatch, program):
    """Preserve the real PTY, process lifecycle, flags and stream handling."""
    create = asyncio.create_subprocess_exec
    spawned = []

    async def start(*args, **kwargs):
        assert args[:3] == ("hermes", "auth", "add")
        assert kwargs["start_new_session"] and kwargs["stderr"] == asyncio.subprocess.DEVNULL
        fake = ("import os, sys, termios, time\n"
                "assert sys.stdin.isatty() and sys.stdout.isatty()\n"
                "assert not termios.tcgetattr(0)[3] & termios.ECHO\n"
                "print('synthetic unrelated private console text',file=sys.stderr)\n"
                "print('synthetic unrelated private console text')\n")
        proc = await create(sys.executable, "-I", "-u", "-c", fake + program, **kwargs)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(login.asyncio, "create_subprocess_exec", start)
    return spawned


@pytest.mark.parametrize("name", ["nous", "grok", "copilot"])
def test_native_device_prompt_only(monkeypatch, name, capsys):
    program = ""
    if name == "nous":
        program += 'assert input("Import shared credentials? ") == "n"\nprint()\n'
    if name == "copilot":
        program += f'print("  Open this URL in your browser: {DEVICE[name]}")\nprint("  Enter this code: ABCD-5678")\n'
    else:
        program += f'print("  1. Open: {DEVICE[name]}")\nprint("  2. If prompted, enter code: ABCD-5678")\n'
    saved = {
        "nous": "Saved nous OAuth device-code credentials: radhouse",
        "grok": "Added xai-oauth OAuth credential #1",
        "copilot": "Added copilot credential #1",
    }
    procs = child(monkeypatch, program + f'print("{saved[name]}")')
    prompts = []
    asyncio.run(asyncio.wait_for(login.login(name, command(name), prompts.append, None), 5))
    assert prompts == [{"url": DEVICE[name], "code": "ABCD-5678"}]
    assert procs[0].returncode == 0
    assert capsys.readouterr() == ("", "")


def test_native_google_prompt_roundtrip(monkeypatch, capsys):
    child(monkeypatch, f'''
print("Open this URL to authorize Hermes with Google AI Ultra plan:")
print("  {GOOGLE}")
assert input() == "{CALLBACK}"
print("Signed in to Google AI Ultra plan (private@example.test)")
''')
    prompts = []

    async def receive():
        assert prompts == [{"url": GOOGLE, "callback": True}]
        return CALLBACK + "&scope=profile&authuser=0"

    asyncio.run(asyncio.wait_for(login.login("google-ultra", command("google-ultra"), prompts.append, receive), 5))
    assert prompts == [{"url": GOOGLE, "callback": True}]
    assert capsys.readouterr() == ("", "")


def test_owner_callback_activates_once_and_clears_handoff(tmp_path, monkeypatch):
    from runtime.hermes.connection_host import Catalog, Setup

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    for key in providers._AUTH_ROUTE_ENV["google-ai-ultra"]:
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "config.yaml").write_text("model: {provider: auto}\n")
    child(monkeypatch, f'''
print("  {GOOGLE}")
assert input() == "{CALLBACK}"
print("Signed in to Google AI Ultra plan (private@example.test)")
''')

    async def connect():
        host = Setup(providers, Catalog([]), login=login.login)
        owner = "a" * 64
        start = await host.dispatch({"op": "connect", "name": "google-ultra", "binding": owner})
        request = {"id": start["id"], "binding": owner}
        while host.result["state"] == "starting":
            await asyncio.sleep(.01)
        assert host.result["url"] == GOOGLE and host.result["callback"]
        reply = dict(request, op="callback", url=CALLBACK)
        assert "error" in await host.dispatch(dict(reply, binding="b" * 64))
        assert (await host.dispatch(reply))["state"] == "starting"
        assert "error" in await host.dispatch(reply)
        await host.task
        assert host.result == {"id": start["id"], "state": "saved"}
        assert host.callback is None
        assert providers.status()["provider"] == "google-ai-ultra"

    asyncio.run(asyncio.wait_for(connect(), 5))


@pytest.mark.parametrize("provider,key", [
    (provider, key)
    for provider, keys in providers._AUTH_ROUTE_ENV.items()
    for key in keys
])
def test_no_login_through_custom_authorization_routes(monkeypatch, provider, key):
    monkeypatch.setenv(key, "fixture")
    plan = next(c for c in providers.CONNECTIONS.values() if c.provider == provider)
    with pytest.raises(ValueError, match="custom_route"):
        providers._check({}, provider, plan.model)


@pytest.mark.parametrize("url", [
    GOOGLE.replace("accounts.google.com", "accounts.google.com.other.test"),
    GOOGLE.replace("accounts.google.com", "owner@accounts.google.com"),
    GOOGLE.replace("https://", "http://"),
    GOOGLE.replace("127.0.0.1", "127.0.0.2"),
    GOOGLE.replace("43817", "888"),
    GOOGLE.replace("peruserquota", "other"),
    GOOGLE.replace("S256", "plain"),
    GOOGLE + "&state=other", GOOGLE + "&client_secret=private", GOOGLE + "#fragment",
])
def test_rejects_untrusted_authorization_links(url):
    with pytest.raises(ValueError):
        login._google_request(url)


@pytest.mark.parametrize("url", [
    CALLBACK.replace(STATE, "x" * 43), CALLBACK.replace("43817", "43816"),
    CALLBACK.replace("127.0.0.1", "localhost"), CALLBACK.replace("http:", "https:"),
    CALLBACK.replace("code=", "code=%0A"), CALLBACK.replace("code=", "code=%00"),
    CALLBACK + "&state=" + STATE, CALLBACK + "&code=duplicate", CALLBACK + "&error=access_denied",
    CALLBACK + "#fragment", CALLBACK + "\n", CALLBACK + "a" * 4097,
])
def test_callback_must_match_original_request(url):
    with pytest.raises(ValueError):
        login._callback(url, REDIRECT, STATE)


@pytest.mark.parametrize("name,url", [
    ("copilot", "https://github.com/login/device?next=other"),
    ("nous", "https://portal.nousresearch.com/device?code=DIFFERENT"),
    ("nous", "https://portal.nousresearch.com/device?redirect_uri=other"),
    ("grok", "https://accounts.x.ai.evil.test/device"),
    ("grok", "https://accounts.x.ai@evil.test/device"),
    ("grok", "https://accounts.x.ai/login"),
    ("grok", "https://accounts.x.ai:999/device"),
    ("nous", "https://accounts.x.ai/device"),
])
def test_devices_are_provider_bound(name, url):
    with pytest.raises(ValueError):
        login._device(name, url, "ABCD-5678")


def test_zero_exit_after_declining_is_not_success(monkeypatch):
    child(monkeypatch, 'print("Login cancelled.")')
    with pytest.raises(ValueError, match="^subscription_login_failed$"):
        asyncio.run(login.login("google-ultra", command("google-ultra"), None, None))


def test_cancellation_reaps_waiting_child(monkeypatch):
    procs = child(monkeypatch, f'print("  {GOOGLE}")\ntime.sleep(20)')

    async def cancel():
        ready = asyncio.Event()
        task = asyncio.create_task(login.login(
            "google-ultra", command("google-ultra"), lambda _: ready.set(), asyncio.Event().wait))
        await asyncio.wait_for(ready.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert procs[0].returncode is not None

    asyncio.run(cancel())


def test_rejects_cli_injection_before_pty(monkeypatch):
    monkeypatch.setattr(os, "openpty", lambda: pytest.fail("PTY should not open"))
    with pytest.raises(ValueError, match="invalid_subscription_command"):
        asyncio.run(login.login("nous", command("nous") + ["--insecure"], None, None))
