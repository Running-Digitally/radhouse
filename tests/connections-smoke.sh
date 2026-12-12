#!/bin/sh
# Two local images, one disposable volume, no host binds, ports or external network.
set -eu
web=$1
hermes=$2
work=$(docker volume create)
gateway=""
cleanup() {
    if [ -n "$gateway" ]; then docker stop -t 5 "$gateway" >/dev/null || true; fi
    # Docker can report a stopped container before --rm detaches the volume.
    for attempt in 1 2 3 4 5; do
        if docker volume rm "$work" >/dev/null 2>&1; then return; fi
        sleep 1
    done
    docker volume rm "$work" >/dev/null
}
trap cleanup EXIT
trap 'exit 1' INT TERM
dir=/run/radhouse-connections
gateway=$(docker run --pull=never --rm --init --detach --network none \
    -e RADHOUSE_CONNECTION_SOCKET="$dir/setup.sock" \
    -v "$work:$dir" --entrypoint python "$hermes" -c '
import os, secrets
os.environ["API_SERVER_KEY"] = secrets.token_urlsafe(32)
os.execv("/usr/local/bin/radhouse-hermes-entrypoint",
         ["entrypoint", "hermes", "gateway", "run"])
')
docker run --pull=never --rm --network none -i \
    -e RADHOUSE_CONNECTION_SOCKET="$dir/setup.sock" \
    -v "$work:$dir:ro" "$web" python - <<'PY'
from pathlib import Path
import os
import subprocess
import sys
import time
import secrets

from fastapi.testclient import TestClient
from radhouse.chat.main import app_factory

path = Path(os.environ["RADHOUSE_CONNECTION_SOCKET"])
for _ in range(100):
    if path.is_socket():
        break
    time.sleep(.1)
assert path.is_socket() and path.stat().st_mode & 0o777 == 0o600
os.environ["RADHOUSE_CHAT_CONFIG"] = "/state/chat.json"
password = secrets.token_urlsafe(28)
subprocess.run([sys.executable, "-m", "radhouse.chat", "init-owner", "--state-dir", "/state",
                "--no-totp", "--hermes-endpoint", "http://127.0.0.1:8642"],
               env={**os.environ, "RADHOUSE_OWNER_PASSWORD":password}, stdout=subprocess.DEVNULL, check=True)
origin = "http://127.0.0.1:8090"
with TestClient(app_factory(), base_url=origin) as client:
    assert client.get("/connections/status").status_code == 401
    client.headers.update({"origin": origin})
    login = client.post("/auth/login", json={"username":"owner","password":password})
    assert login.status_code == 200 and login.json()["features"]["connections"] is True
    client.headers.update({"x-radhouse-csrf":login.json()["csrf_token"]})
    status = client.get("/connections/status").json()
    assert status["total"] > 0 and status["default"]["provider"] is None
    print(status["total"], "catalog entries")
    for query in ["google", "spotify", ""]:
        result = client.get("/connections/marketplace", params={"query":query}).json()
        assert result["items"] and (not query or result["items"][0]["name"] == query)
    for name,provider in [("openai","openai-api"),("gemini","gemini")]:
        result = client.post("/connections/connect",json={"name":name,"key":secrets.token_hex(24)}).json()
        for _ in range(150):
            if result["state"] != "starting":
                break
            time.sleep(.1)
            result = client.post("/connections/poll",json={"id":result["id"]}).json()
        assert result["state"] == "saved", result.get("state")
        assert client.get("/connections/status").json()["default"]["provider"] == provider
        print("Synthetic setup passed for",provider)
    assert client.post("/auth/logout",json={}).status_code == 204
    assert client.get("/connections/status").status_code == 401
PY

# Exercise the installed CLI and its actual device prompt in a second disposable
# profile. Only the network exchanges are stubbed. No account is contacted.
docker run --pull=never --rm --network none -i "$hermes" python - <<'PY'
import asyncio
import sys
sys.path.insert(0, "/opt/radhouse")
import connection_host
import providers

stub = """
import runpy, shutil, time
from hermes_cli import auth_codex
auth_codex._codex_request_device_code = lambda *args: {
    'user_code': 'DEMO-1234', 'interval': 1, 'device_auth_id': 'synthetic'}
auth_codex._codex_poll_authorization_code = lambda *args, **kwargs: time.sleep(.5)
auth_codex._codex_exchange_authorization_code = lambda *args: {
    'access_token': 'synthetic-access', 'refresh_token': 'synthetic-refresh'}
runpy.run_path(shutil.which('hermes'), run_name='__main__')
"""

async def offline_auth(name, args, key, issue):
    await connection_host.run_auth(name, [sys.executable, "-c", stub, *args[1:]], key, issue)

async def check():
    setup = connection_host.Setup(providers, connection_host.Catalog([]), offline_auth)
    binding = "a" * 64
    job = await setup.dispatch({"op": "connect", "binding": binding, "name": "chatgpt"})
    saw_code = False
    async with asyncio.timeout(30):
        while not setup.task.done():
            result = await setup.dispatch({"op": "poll", "binding": binding, "id": job["id"]})
            saw_code |= result.get("code") == "DEMO-1234"
            await asyncio.sleep(.025)
    assert saw_code and setup.result["state"] == "saved", setup.result["state"]
    assert providers.status()["provider"] == "openai-codex"
    print("Stock Hermes ChatGPT device flow passed with offline responses")
asyncio.run(check())
PY
