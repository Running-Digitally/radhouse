#!/bin/sh
# Exercise the installed Hermes CLI, Google plugin and terminal handoff.
# No sign-ins, host profile, network or persistent storage.
set -eu
docker run --rm --pull=never --network none --read-only -i \
    --tmpfs /tmp:rw,nosuid,nodev,size=256m --cap-drop ALL --security-opt no-new-privileges \
    -e HOME=/tmp/fixture -e HERMES_HOME=/tmp/fixture/.hermes \
    -e HERMES_SKIP_UPDATE_CHECK=1 -e HERMES_SKIP_DEFAULT_PLUGINS=1 \
    --entrypoint python "$1" -I - <<'PY'
import asyncio
import os
from pathlib import Path
import runpy
import sys
from urllib.parse import parse_qs, urlsplit

base = Path("/opt/radhouse")
home = Path(os.environ["HERMES_HOME"])
home.mkdir(parents=True, mode=0o700)
(home / "config.yaml").write_text("model: {provider: auto}\n")
assert runpy.run_path(str(base / "bundle_google.py"))["seed"](home, {})
login = runpy.run_path(str(base / "subscription_login.py"))["login"]
providers = runpy.run_path(str(base / "providers.py"))

# Replace only external exchanges inside the child. Exercise the real
# argument parser, plugins, PKCE state and callback reader, and pool save.
stub = """
import os, runpy, shutil
from hermes_cli import auth, auth_xai, auth_oauth_pkce_plugin
os.environ['GOOGLE_OAUTH_CLIENT_SECRET'] = 'synthetic'
tokens = dict(access_token='synthetic-access', refresh_token='synthetic-refresh', expires_in=3600)
def exchange(provider, cfg, data, **kwargs):
    assert provider == 'google-ai-ultra' and data['code'] == '4/offline'
    assert data['nonce'] and data['code_verifier']
    return {k: v for k, v in tokens.items() if k != 'expires_in'}
auth_oauth_pkce_plugin._post_token = exchange
def device(url):
    return dict(verification_uri=url, verification_uri_complete=url+'?user_code=DEMO-1234',
                user_code='DEMO-1234', device_code='offline', interval=1, expires_in=60)
auth._request_device_code = lambda **kw: device('https://portal.nousresearch.com/device')
auth._poll_for_token = lambda **kw: tokens
auth.refresh_nous_oauth_from_state = lambda state, **kw: state
auth._xai_oauth_discovery = lambda timeout: dict(token_endpoint='https://auth.x.ai/oauth2/token')
auth_xai._xai_oauth_request_device_code = lambda client: device('https://accounts.x.ai/oauth2/device')
auth._xai_oauth_poll_device_token = lambda *a, **kw: tokens
runpy.run_path(shutil.which('hermes'), run_name='__main__')
"""
create = asyncio.create_subprocess_exec
async def offline(*args, **kwargs):
    return await create(sys.executable, "-I", "-c", stub, *args[1:], **kwargs)
asyncio.create_subprocess_exec = offline

async def check(name):
    spec = providers["CONNECTIONS"][name]
    args = providers["auth_command"](spec.provider)
    prompts = []
    async def respond():
        assert prompts[0]["callback"]
        params = parse_qs(urlsplit(prompts[0]["url"]).query)
        return params["redirect_uri"][0] + "?code=4%2Foffline&state=" + params["state"][0]
    await asyncio.wait_for(login(name, args, prompts.append, respond), 30)
    assert len(prompts) == 1
    if name != "google-ultra":
        assert prompts[0]["code"] == "DEMO-1234"
    print("Offline native Hermes sign-in passed for", name)

for name in ("google-ultra", "nous", "grok"):
    asyncio.run(check(name))
PY
