#!/bin/sh
# Exercise the two final Linux images with fresh state and no host mounts or published ports.
set -eu
cd "$(dirname "$0")/.."
sidecar=${1:?Pass locally built sidecar and browser image references}
browser=${2:?Pass the locally built browser image reference}
network=
guest=
cleanup() {
    if [ -n "$guest" ]; then docker stop -t 10 "$guest" >/dev/null || true; fi
    if [ -n "$network" ]; then docker network rm "$network" >/dev/null; fi
}
trap cleanup EXIT
trap 'exit 1' INT TERM
RADHOUSE_BROWSER_CREDENTIAL="$(python3 -c 'import secrets; print(secrets.token_urlsafe(36))')"
export RADHOUSE_BROWSER_CREDENTIAL
network="$(docker network create --internal "radhouse-test-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')")"
guest="$(docker run --init --rm -d --pull=never --network "$network" --network-alias browser --cap-drop=ALL \
    --security-opt=no-new-privileges --security-opt=seccomp=./runtime/selkies/seccomp-chromium.json \
    --shm-size 1g -e RADHOUSE_BROWSER_CREDENTIAL "$browser" \
    python -P runtime/selkies/space_guest.py --state /state/browser --reconcile-on-boot \
    --proxy http://unavailable:18082 --port 8080)"

docker run --init --rm -i --pull=never --network "$network" --security-opt=no-new-privileges \
    -e RADHOUSE_BROWSER_CREDENTIAL "$sidecar" python -B - <<'PY'
import asyncio
import os
from pathlib import Path
import secrets
import time

import aiohttp
from runtime.hermes.sidecar import SidecarConfig, SidecarServer


async def check():
    cfg = SidecarConfig(port=0, token=secrets.token_urlsafe(36), state_dir=Path("/state/sidecar"),
                        allow_internal_http=True, browser_network_kind="container-browser-v1",
                        browser_endpoint="http://browser:8080",
                        browser_service_token=os.environ["RADHOUSE_BROWSER_CREDENTIAL"])
    owner = dict(conversation_id="fixture", principal_id="owner", auth_session_digest="a" * 64,
                 binding_revision=1, tab_id="test-tab")
    async with SidecarServer(cfg) as sidecar, aiohttp.ClientSession() as client:
        for _ in range(50):
            try:
                _, writer = await asyncio.open_connection("browser", 8080)
                writer.close()
                await writer.wait_closed()
                break
            except OSError:
                await asyncio.sleep(.1)
        else:
            raise RuntimeError("Browser guest did not start")

        async def request(path, **fields):
            url = f"http://127.0.0.1:{sidecar.bound_port}/v1/browser-sessions/{path}"
            body = dict(owner=owner, session_id="synthetic", auth_expires_at=time.time() + 120,
                        request_id=secrets.token_hex(16), **fields)
            async with client.post(url, json=body, headers={"Authorization": f"Bearer {cfg.token}"}) as res:
                res.raise_for_status()
                return await res.json()

        opened = await request("open")
        assert opened["state"] == "live" and opened["stream"]["token"]
        assert opened["url"] is None and opened["title"] is None
        control = opened["control"]
        assert control["mode"] == "human" and control["observation_mode"] == "private"
        reset = await request("synthetic/reset", generation=opened["generation"],
                              revision=control["revision"], lease_id=control["lease_id"])
        assert reset["profile_reset"] and reset["state"] == "idle"
        reopened = await request("open")
        assert reopened["state"] == "live" and reopened["generation"] != opened["generation"]
        assert reopened["control"]["observation_mode"] == "private"
        print("Private browser launched, retired, reset its profile and opened a new generation.")


asyncio.run(asyncio.wait_for(check(), timeout=100))
PY
