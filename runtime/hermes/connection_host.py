"""Local Hermes setup bridge. One web-only Unix socket, no network listener.

The web worker never mounts Hermes home. Only a small allowlist of setup
operations can invoke the installed Hermes CLI. Its output is never relayed.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

DIRECT = frozenset({"chatgpt", "openai", "gemini", "anthropic", "openrouter"})
DEVICE_PAGE = "https://auth.openai.com/codex/device"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
CODE = re.compile(r"[A-Z0-9]{3,6}-[A-Z0-9]{3,6}")
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
PIN = re.compile(r"[a-f0-9]{40}")
PAGE_SIZE = 8


class Catalog:
    def __init__(self, items):
        self.items = [item for item in items
                      if NAME.fullmatch(item["name"]) and PIN.fullmatch(item["sha"])]

    def search(self, query, offset):
        words = query.lower().split()
        matches = []
        for item in self.items:
            text = " ".join(str(item.get(key, "")) for key in
                            ("name", "category", "description", "tools")).lower()
            if all(word in text for word in words):
                matches.append(item)
        matches.sort(key=lambda row: (row["name"] != query.lower().strip(),
                                     row.get("tier") != "official", row["name"]))
        return {"total": len(matches), "items": matches[offset:offset + PAGE_SIZE]}


async def run_auth(name, args, key, on_code):
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
        env={**os.environ, "PYTHONUNBUFFERED": "1", "NO_COLOR": "1"})
    try:
        if key:
            proc.stdin.write(key.encode() + b"\n")
            await proc.stdin.drain()
        proc.stdin.close()
        saw_page = False
        expect_code = False
        issued = False
        async for raw in proc.stdout:
            if name != "chatgpt":
                continue
            line = ANSI.sub("", raw.decode("utf-8", "replace")).strip()
            if expect_code and line:
                if not CODE.fullmatch(line):
                    raise ValueError("invalid_device_prompt")
                on_code(line)
                issued = True
                expect_code = False
            elif line == DEVICE_PAGE:
                saw_page = True
            elif saw_page and line == "2. Enter this code:":
                expect_code = True
        if await proc.wait() != 0 or (name == "chatgpt" and not issued):
            raise ValueError("provider_login_failed")
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


EXTERNAL = frozenset({"google-ultra", "nous", "grok", "copilot"})
SUBSCRIPTIONS = EXTERNAL | {"chatgpt"}


async def plugin_command(action, name, sha):
    import signal
    import sys
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "/opt/radhouse/marketplace_ui.py", action, name, sha,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
    try:
        if await proc.wait() != 0:
            raise ValueError("plugin_change_failed")
    finally:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await proc.wait()


def _chat_route(row):
    """Keep plain OpenAI model IDs, but honor explicit non-chat capabilities."""
    caps = row.get("capabilities")
    if not isinstance(caps, dict):
        return True
    formats = caps.get("supported_inbound_formats")
    if isinstance(formats, list) and formats:
        return "openai-chat-completions" in formats
    if "chat_completions" in caps:
        return caps["chat_completions"] is True
    return not any(caps.get(kind) is True for kind in (
        "image_generation", "image_editing", "decisions", "systemone",
    ))


async def discover(providers, url, key):
    import httpx

    headers = {"Accept-Encoding": "identity"}
    if key != providers._NO_KEY:
        headers["Authorization"] = "Bearer " + key
    try:
        async with asyncio.timeout(3.5), httpx.AsyncClient(
                trust_env=False, follow_redirects=False, timeout=3) as client:
            async with client.stream("GET", url + "/models", headers=headers) as response:
                if response.status_code in (401, 403):
                    raise ValueError("local_auth")
                if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                    raise ValueError("local_response")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 512 * 1024:
                        raise ValueError("local_response")
    except (TimeoutError, httpx.HTTPError):
        raise ValueError("local_unreachable") from None
    try:
        listing = json.loads(data)
    except (ValueError, RecursionError):
        raise ValueError("local_response") from None
    if not isinstance(listing, dict) or not isinstance(listing.get("data"), list):
        raise ValueError("local_response")
    models = set()
    mixed = False
    for row in listing["data"]:
        if not isinstance(row, dict) or not providers.local_model(row.get("id")) or row["id"] == key:
            continue
        if _chat_route(row):
            models.add(row["id"])
        else:
            mixed = True
    if not models:
        raise ValueError("local_empty")
    # Stock Hermes can otherwise re-fetch the unfiltered catalog on picker refresh.
    return sorted(models)[:512], mixed


class Setup:
    def __init__(self, providers, catalog, auth=run_auth, available_tools=None,
                 login=None, installed=None, change=plugin_command, restart=None, skills=None, profile=None, settings=None):
        self.providers = providers
        self.catalog = catalog
        self.auth = auth
        self.login = login
        self.installed = installed
        self.change = change
        self.restart = restart
        self.skills = skills
        self.profile = profile
        self.settings = settings
        self.configuring = False
        self.available_tools = available_tools
        self.task = None
        self.result = {}
        self.binding = self.callback = self.device = self.operation = None
        self.expires = 0
        self.needs_reload = False
        self.checking_local = False

    def _begin(self, binding, operation, name, work):
        self.binding, self.device, self.operation = binding, name, operation
        self.result = {"id": secrets.token_hex(16), "state": "starting"}
        self.expires = time.monotonic() + 610
        self.task = asyncio.create_task(self._finish(work, 60 if operation == "connect" and name not in SUBSCRIPTIONS else 600))
        return dict(self.result)

    async def _finish(self, work, timeout):
        try:
            async with asyncio.timeout(timeout):
                await work()
            self.result["state"] = "saved"
        except asyncio.CancelledError:
            self.result["state"] = "cancelled"
            raise
        except TimeoutError:
            self.result["state"] = "expired"
        except (SystemExit, Exception):
            self.result["state"] = "failed"
        finally:
            self.callback = None
            for key in ("code", "url", "callback"):
                self.result.pop(key, None)
            self.expires = time.monotonic() + 90

    async def _connect(self, name, provider, model, key):
        def show(code):
            self.result.update(state="waiting", code=code)

        def emit(fields):
            if fields.get("callback"):
                self.callback = asyncio.get_running_loop().create_future()
            self.result.update(state="waiting", **fields)

        args = self.providers.auth_command(provider)
        if name in EXTERNAL:
            await self.login(name, args, emit, lambda: self.callback)
        else:
            await self.auth(name, args, key, show)
        self.providers.activate(provider, model)

    async def _plugin(self, action, name, sha):
        if action != "apply":
            await self.change(action, name, sha)
        if action in {"enable", "disable", "apply"} or name == "github-copilot":
            self.needs_reload = True
            self.result["state"] = "reloading"
            if self.restart:
                await self.restart()
                self.needs_reload = False

    def _grants(self, requested):
        if not self.available_tools:
            return []
        configured = os.getenv("RADHOUSE_PLUGIN_GRANTS", "").strip()
        raw = configured or requested
        if not raw:
            return []
        allowed = self.available_tools(Path(os.environ["HERMES_HOME"]), self.catalog.items, raw)
        return [row["name"] + "@" + row["sha"] + ":" + tool
                for row in self.catalog.items for tool in allowed.get(row["name"], [])]

    def _catalog(self, body):
        query, offset = body["query"], body["offset"]
        if not isinstance(query, str) or len(query) > 100 or type(offset) is not int or not 0 <= offset <= 100000:
            return {"error": "invalid_request"}
        catalog = self.catalog
        if not self.installed:
            return catalog.search(query, offset)
        home = Path(os.environ["HERMES_HOME"])
        if body.get("installed") is True:
            states = self.installed(home, catalog.items)
            catalog = Catalog([row for row in catalog.items if states.get(row["name"]) in ("enabled", "installed")])
        page = catalog.search(query, offset)
        states = self.installed(home, page["items"])
        page["items"] = [dict(row, status=states.get(row["name"], "available")) for row in page["items"]]
        return page

    async def local(self, body):
        self.checking_local = True
        try:
            url, key = self.providers.local_credentials(body["address"], body.get("key", ""), body.get("saved", ""))
            models, mixed = await discover(self.providers, url, key)
            if body["op"] == "local_models":
                return {"address": url, "models": models}
            if body["model"] not in models:
                return {"error": "local_changed"}
            return self.providers.activate("custom:" + self.providers.local_id(url), body["model"],
                                           local=(url, key, models), pin_catalog=mixed)
        except ValueError as exc:
            allowed = {"invalid_request", "local_address", "local_response", "local_unreachable",
                       "local_auth", "local_empty", "local_limit"}
            return {"error": str(exc) if str(exc) in allowed else "check_provider_config"}
        finally:
            self.checking_local = False

    async def dispatch(self, body):
        op = body["op"]
        running = self.task and not self.task.done()
        if op == "status":
            data = {"default": self.providers.status(), "total": len(self.catalog.items),
                    "needs_reload": self.needs_reload,
                    "models": {name: row.model for name, row in self.providers.CONNECTIONS.items()}}
            data["local_servers"] = self.providers.local_servers()
            if self.installed:
                candidate = [row for row in self.catalog.items if row["name"] == "github-copilot"]
                if candidate:
                    data["copilot_status"] = self.installed(Path(os.environ["HERMES_HOME"]), candidate).get("github-copilot", "available")
            if running and self.binding == body.get("binding") and time.monotonic() <= self.expires:
                data.update(pending_device=self.result["id"], operation=self.operation, target=self.device)
            return data
        if self.configuring and op in {"plugin_settings", "plugin", "connect", "local"}:
            return {"error": "setup_in_progress"}
        if op == "plugin_settings" and self.settings:
            if running or getattr(self, "checking_local", False):
                return {"error": "setup_in_progress"}
            self.configuring = True
            try:
                result = await asyncio.to_thread(self.settings, body, self.catalog.items)
                if result.get("state") == "saved":
                    self.needs_reload = True
                return result
            finally:
                self.configuring = False
        if op == "agent_profile" and self.profile:
            if running:
                return {"error": "profile_unavailable"}
            return await asyncio.to_thread(self.profile, body)
        if op in {"skill_list", "skill_read"} and self.skills:
            return await asyncio.to_thread(self.skills, body)
        if op == "grants":
            return {"grants": self._grants(body.get("requested", ""))}
        if op == "catalog":
            return self._catalog(body)
        binding = body["binding"]
        if not re.fullmatch("[a-f0-9]{64}", binding):
            return {"error": "invalid_request"}
        if op in {"connect", "plugin", "skill_create", "local", "local_models"} and (running or self.checking_local):
            return {"error": "setup_in_progress"}
        if op == "skill_create" and self.skills:
            return await asyncio.to_thread(self.skills, body)
        if op in {"local_models", "local"}:
            return await self.local(body)
        if op == "plugin":
            action, name, pin = body["action"], body["name"], body["sha"]
            if action == "apply" and self.needs_reload and self.restart:
                return self._begin(binding, action, "", lambda: self._plugin(action, "", ""))
            if (not self.installed or action not in {"install","enable","disable"}
                    or not NAME.fullmatch(name) or not PIN.fullmatch(pin)):
                return {"error": "invalid_request"}
            row = next((r for r in self.catalog.items if r["name"] == name and r["sha"] == pin), None)
            if not row or (name == "github-copilot" and action != "disable" and body.get("provider_consent") is not True):
                return {"error": "invalid_request"}
            status = self.installed(Path(os.environ["HERMES_HOME"]), [row]).get(name, "available")
            if status != {"install":"available","enable":"installed","disable":"enabled"}[action]:
                return {"error": "plugin_conflict"}
            if (name == "github-copilot" and action == "disable"
                    and self.providers.status()["provider"] == self.providers.CONNECTIONS["copilot"].provider):
                return {"error": "plugin_is_default_provider"}
            return self._begin(binding, action, name, lambda: self._plugin(action, name, pin))
        if op == "connect":
            name = body["name"]
            key = body.get("key", "")
            if (name not in DIRECT | EXTERNAL or (name in EXTERNAL and not self.login)
                    or (name in SUBSCRIPTIONS and key)
                    or (name not in SUBSCRIPTIONS and not re.fullmatch(r"[!-~]{8,2048}", key))):
                return {"error": "invalid_request"}
            spec = self.providers.CONNECTIONS[name]
            model = body.get("model") or spec.model
            try:
                self.providers.preflight(spec.provider, model)
            except (SystemExit, Exception):
                return {"error": "check_provider_config"}
            return self._begin(binding, "connect", name, lambda: self._connect(name, spec.provider, model, key))
        if (op not in {"poll", "cancel", "callback"} or self.binding != binding or
                self.result.get("id") != body["id"] or time.monotonic() > self.expires):
            return {"error": "setup_not_found"}
        if op == "callback":
            value = body["url"]
            if (self.device != "google-ultra" or not self.callback or self.callback.done()
                    or not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{4,5}/oauth2callback\?[!-~]{1,4048}", value)):
                return {"error": "invalid_request"}
            self.callback.set_result(value)
            self.result = {"id": body["id"], "state": "starting"}
        if op == "cancel" and running:
            if self.operation != "connect":
                return {"error": "invalid_request"}
            task = self.task
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if task.cancelled():
                return {"id": body["id"], "state": "cancelled"}
            if self.result.get("id") != body["id"]:
                return {"error": "setup_not_found"}
        return dict(self.result)


async def serve_client(setup, reader, writer):
    try:
        async with asyncio.timeout(5):
            body = json.loads(await reader.readline())
            result = await setup.dispatch(body)
            writer.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")
            await writer.drain()
    except Exception:
        # Never log upstream output or a client payload.
        pass
    finally:
        writer.close()


async def serve(setup, path):
    os.umask(0o077)
    directory = path.parent.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
            or directory.st_mode & 0o077):
        raise ValueError("private_directory_required")
    if path.is_socket() and not path.is_symlink():
        path.unlink()
    server = await asyncio.start_unix_server(
        lambda r, w: serve_client(setup, r, w), path=str(path), limit=65_536)
    path.chmod(0o600)
    async with server:
        await server.serve_forever()


class Gateway:
    """Relaunch only the owned child after Hermes drains its running turns."""
    def __init__(self):
        self.process = None
        self.stopping = False
        self.reload_requested = False
        self.started = asyncio.Event()

    def stop(self):
        self.stopping = True
        if self.process and self.process.returncode is None:
            self.process.terminate()

    async def ready(self):
        async with asyncio.timeout(90):
            while self.process and self.process.returncode is None:
                try:
                    _, writer = await asyncio.open_connection("127.0.0.1", 8642)
                    writer.close()
                    await writer.wait_closed()
                    return
                except OSError:
                    await asyncio.sleep(.25)
        raise ValueError("gateway_unavailable")

    async def restart(self):
        import signal
        await self.ready()
        self.started.clear()
        self.reload_requested = True
        self.process.send_signal(signal.SIGUSR1)
        await self.started.wait()
        await self.ready()

    async def run(self):
        import signal
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stop)
        try:
            while not self.stopping:
                self.process = await asyncio.create_subprocess_exec("hermes", "gateway", "run")
                self.started.set()
                if self.stopping:
                    self.stop()
                code = await self.process.wait()
                if not self.reload_requested or self.stopping:
                    return code
                self.reload_requested = False
        finally:
            self.stop()


async def main():
    import importlib.util
    import runpy
    import sys

    base = Path(__file__).parent
    spec = importlib.util.spec_from_file_location("radhouse_setup_providers", base / "providers.py")
    providers = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = providers
    spec.loader.exec_module(providers)
    catalog = Catalog(json.loads((base / "marketplace.json").read_text()))
    tools = runpy.run_path(str(base / "marketplace_grants.py"))["available_tools"]
    login = runpy.run_path(str(base / "subscription_login.py"))["login"]
    installed = runpy.run_path(str(base / "marketplace_ui.py"))["installed_state"]
    skills = runpy.run_path(str(base / "chat_skills.py"))["handle"]
    profile = runpy.run_path(str(base / "agent_files.py"))["handle"]
    settings = runpy.run_path(str(base / "plugin_settings.py"))["handle"]
    gateway = Gateway()
    setup = Setup(providers, catalog, available_tools=tools, login=login,
                  installed=installed, restart=gateway.restart, skills=skills, profile=profile, settings=settings)
    server = asyncio.create_task(serve(setup, Path(os.environ["RADHOUSE_CONNECTION_SOCKET"])))
    worker = asyncio.create_task(gateway.run())
    done, _ = await asyncio.wait({server, worker}, return_when=asyncio.FIRST_COMPLETED)
    if server in done:
        gateway.stop()
        await server
    return await worker


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
