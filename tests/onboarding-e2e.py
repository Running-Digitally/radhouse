"""Browser -> production web -> real pinned Hermes in a throwaway Compose project.
No owner profiles, provider network or secrets from an existing deployment.
"""
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time
from urllib.request import urlopen

root = Path(__file__).resolve().parents[1]
os.chdir(root)
project = "rh-ui-" + secrets.token_hex(6)
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
origin = f"http://127.0.0.1:{port}"
env = {k:v for k,v in os.environ.items() if k in ("PATH","HOME","DOCKER_HOST","DOCKER_CONTEXT","TMPDIR")}
env["RADHOUSE_WEB_PORT"] = str(port)

# Reuse the native CLI smoke-test stubs. The gateway and marketplace
# processes are unmodified. Only the auth command gets offline OAuth answers.
def stub(file):
    return Path("tests", file).read_text().split('stub = """', 1)[1].split('"""', 1)[0].split("runpy.run_path(shutil.which")[0]


native = "/opt/hermes-agent/.venv/bin/hermes"
wrapper = f"""#!/opt/hermes-agent/.venv/bin/python
import os, sys, time
if sys.argv[1:3] != ["auth", "add"]:
    os.execv("{native}", ["hermes", *sys.argv[1:]])
{stub("subscription-smoke.sh")}
{stub("connections-smoke.sh")}
auth_codex._codex_poll_authorization_code = lambda *a, **kw: time.sleep(3)
auth._poll_for_token = lambda **kw: (time.sleep(3), tokens)[1]
auth._xai_oauth_poll_device_token = lambda *a, **kw: (time.sleep(3), tokens)[1]
if sys.argv[3] == "copilot":
    import io, json, urllib.request
    def github(req, **kwargs):
        if req.full_url == "https://github.com/login/device/code":
            response = device("https://github.com/login/device")
        elif req.full_url == "https://github.com/login/oauth/access_token":
            response = dict(access_token="gho_"+"offline-fixture")
        else:
            raise OSError
        return io.BytesIO(json.dumps(response).encode())
    urllib.request.urlopen = github
runpy.run_path("{native}", run_name="__main__")
"""
launch = f"""
import os,pathlib
p=pathlib.Path("/tmp/offline/bin/hermes")
p.parent.mkdir(parents=True)
p.write_text({wrapper!r})
p.chmod(0o700)
os.environ["PATH"]=str(p.parent)+":"+os.environ["PATH"]
os.execv("/usr/local/bin/radhouse-hermes-entrypoint",["entrypoint","hermes","gateway","run"])
"""
compose = ["docker","compose","--env-file","/dev/null","-p",project]
cfg = json.loads(subprocess.check_output(compose+["-f","docker-compose.yml","config","--format","json"],env=env))
services = cfg["services"]
del services["radhouse-browser-egress"]
del services["radhouse-browser"]
services["radhouse-sidecar"]["depends_on"].pop("radhouse-browser")
services["hermes-v1"]["networks"].pop("radhouse-egress")
services["hermes-v1"]["entrypoint"]=["python","-c",launch]
for network in ("radhouse-egress", "radhouse-browser-egress-net"):
    cfg["networks"].pop(network)
for service in services.values():
    service.pop("build")
    service["restart"] = "no"
for name, image in {"radhouse-sidecar":"side","radhouse-web":"web","radhouse-init":"web","hermes-v1":"fixture"}.items():
    services[name]["image"]="radhouse-onboard-"+image+":local"
services["model-fixture"] = {
    "image": "radhouse-onboard-web:local", "networks": ["radhouse-internal"],
    "entrypoint": ["python", "-c", Path("tests/fixtures/local-model.py").read_text()],
}
assert all(row["name"].startswith(project+"_") for row in cfg["volumes"].values())
assert services["radhouse-web"]["environment"]["RADHOUSE_ORIGIN"] == origin
assert services["radhouse-web"]["ports"][0]["host_ip"] == "127.0.0.1"
assert set(services["hermes-v1"]["networks"]) == {"radhouse-internal"}

with tempfile.TemporaryDirectory() as tmp:
    file = Path(tmp,"stack.json")
    file.write_text(json.dumps(cfg))
    def stack(*args, **kwargs):
        return subprocess.run(compose+["-f",str(file),*args],env=env,**kwargs)
    def ready():
        for _ in range(160):
            try:
                with urlopen(origin+"/healthz",timeout=2) as res:
                    if res.status==200:
                        return
            except OSError:
                pass
            time.sleep(.25)
        raise RuntimeError("Workspace did not become ready")
    try:
        stack("up","--no-build","--pull","never","-d",check=True)
        ready()
        fixture = stack("ps", "-q", "model-fixture", check=True, text=True, capture_output=True).stdout.strip()
        address = subprocess.check_output(["docker", "inspect", "--format",
            "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", fixture], text=True).strip()
        subprocess.run(["node","tests/onboarding-e2e.mjs",origin,address],check=True,timeout=330)
        stack("restart","radhouse-web",check=True)
        ready()
        with urlopen(origin,timeout=3) as response:
            assert b'id="login-view"' in response.read()
        print("Existing owner survived web restart. First run is closed.")
    finally:
        stack("down","--volumes","--timeout","6",check=True)
