"""Static & executable verification for Dockerfiles, Compose topology, seccomp profile, pyproject, and quickstart."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tomllib

import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent


def test_pyproject_includes_psutil_and_ptyprocess_in_runtime_dependencies() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = set(pyproject["project"]["dependencies"])
    assert "psutil==7.2.2" in deps
    assert "ptyprocess==0.7.0" in deps


def test_dockerfile_hermes_python314_cmd_and_plugin_config_bootstrap(tmp_path) -> None:
    text = (REPO_ROOT / "Dockerfile.hermes").read_text(encoding="utf-8")
    assert "ARG PYTHON_IMAGE=python:3.14-slim" in text
    assert 'CMD ["hermes", "gateway", "run"]' in text
    assert "--api-server" not in text

    # Extract and execute the embedded entrypoint Python script against a temp HERMES_HOME.
    match = re.search(
        r"RUN printf '%s\\n' \\\n(.*?)\n\s*> /usr/local/bin/radhouse-hermes-entrypoint",
        text,
        re.DOTALL,
    )
    assert match is not None
    lines = []
    for raw_line in match.group(1).splitlines():
        stripped = raw_line.strip().rstrip("\\").strip()
        assert stripped.startswith("'") and stripped.endswith("'")
        lines.append(stripped[1:-1])
    entrypoint_path = tmp_path / "radhouse-hermes-entrypoint"
    entrypoint_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    entrypoint_path.chmod(0o755)

    hermes_home = tmp_path / "hermes-home"
    proc = subprocess.run(
        [sys.executable, str(entrypoint_path), sys.executable, "-c", "print('ok')"],
        env={"HERMES_HOME": str(hermes_home), "HERMES_MODEL": "openai/gpt-5.4"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == "ok"
    cfg_path = hermes_home / "config.yaml"
    assert cfg_path.is_file()
    assert stat.S_IMODE(cfg_path.lstat().st_mode) == 0o600
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert "browser" in cfg["agent"]["disabled_toolsets"]
    assert cfg["fallback_providers"] == []
    assert "radhouse" in cfg["plugins"]["enabled"]
    assert cfg["plugins"]["entries"]["radhouse"]["allow_tool_override"] is True
    assert cfg["model"]["default"] == "openai/gpt-5.4"


def test_root_dockerfile_browser_stage_trixie_selkies_policies_and_reconcile() -> None:
    text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "libasound2t64" in text
    assert re.search(r"\blibasound2\b(?!t64)", text) is None
    assert "nvidia-ml-py" in text
    assert "runtime/selkies/requirements.txt" in text
    assert "/opt/selkies-web" in text
    assert "runtime/selkies/SELKIES-LICENSE.txt /opt/selkies-web/SELKIES-LICENSE.txt" in text
    assert "COPY runtime/selkies/radhouse-chromium-policy.json /etc/chromium/policies/managed/radhouse.json" in text
    assert "COPY runtime/selkies/radhouse-chromium-policy.json /etc/opt/chrome_for_testing/policies/managed/radhouse.json" in text
    assert '"--reconcile-on-boot"' in text


def test_compose_launches_the_pinned_native_client_in_the_sidecar() -> None:
    services = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())["services"]
    sidecar = services["radhouse-sidecar"]
    guest = services["radhouse-browser"]
    assert sidecar["init"] and guest["init"]
    assert sidecar["build"]["target"] == "radhouse-sidecar"
    assert guest["environment"]["RADHOUSE_CHROMIUM_BIN"] == "/usr/lib/chromium/chromium"

    original = json.loads((REPO_ROOT / "runtime/hermes/native-view-only/source-lock.json").read_text())
    variant = json.loads((REPO_ROOT / "runtime/selkies/native-page-only-lock.json").read_text())
    text = (REPO_ROOT / "Dockerfile").read_text()
    builder = text.split(f'FROM {variant["toolchain_image"]} AS native-client', 1)[1].split("\nFROM ", 1)[0]
    assert original["source_archive_url"] in builder
    assert f'--checksum=sha256:{original["source_archive_sha256"]}' in builder
    assert "verify_source.py . --patched" in builder
    assert "verify_native_variant.py . --patched" in builder
    assert "RADHOUSE_NATIVE_PAGE_ONLY=1" in builder
    assert "cargo build --locked" in builder
    sidecar_image = text.split("FROM radhouse-app AS radhouse-sidecar", 1)[1].split("\nFROM ", 1)[0]
    assert "COPY --from=native-client /opt/agent-browser /usr/local/bin/agent-browser" in sidecar_image
    assert f'agent-browser {original["tag"].removeprefix("v")}' in sidecar_image


def test_seccomp_chromium_profile_allows_userns_and_blocks_dangerous_syscalls() -> None:
    profile_path = REPO_ROOT / "runtime" / "selkies" / "seccomp-chromium.json"
    assert profile_path.is_file()
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    assert profile["defaultAction"] == "SCMP_ACT_ERRNO"

    arches = {entry["architecture"] for entry in profile["archMap"]}
    assert {"SCMP_ARCH_X86_64", "SCMP_ARCH_AARCH64"} <= arches

    allowed = set()
    for rule in profile["syscalls"]:
        if rule.get("action") == "SCMP_ACT_ALLOW":
            allowed.update(rule.get("names", []))

    # The non-root zygote enters an empty root inside a nested user namespace.
    # Compose drops every capability in the container's initial namespace.
    for needed in ("clone", "clone3", "unshare", "setns", "seccomp", "prctl", "chroot"):
        assert needed in allowed, f"Chromium sandbox requires {needed}"

    for dangerous in (
        "ptrace",
        "mount",
        "umount",
        "umount2",
        "pivot_root",
        "bpf",
        "kexec_load",
        "kexec_file_load",
        "init_module",
        "finit_module",
        "delete_module",
        "reboot",
        "swapon",
        "swapoff",
        "keyctl",
        "add_key",
        "request_key",
        "perf_event_open",
        "open_by_handle_at",
        "name_to_handle_at",
        "process_vm_readv",
        "process_vm_writev",
        "userfaultfd",
        "io_uring_setup",
        "io_uring_enter",
        "io_uring_register",
        "sethostname",
        "setdomainname",
        "clock_settime",
        "settimeofday",
        "adjtimex",
    ):
        assert dangerous not in allowed, f"Dangerous syscall must remain blocked: {dangerous}"


def test_docker_compose_networks_volumes_sidecar_env_and_seccomp() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    networks = compose["networks"]
    volumes = compose["volumes"]

    # Isolated dual browser networks: zero sidecar egress!
    assert "radhouse-browser-net" not in networks
    assert networks["radhouse-browser-control"]["internal"] is True
    assert networks["radhouse-browser-egress-net"]["internal"] is True
    assert networks["radhouse-internal"]["internal"] is True

    assert set(services["radhouse-sidecar"]["networks"]) == {"radhouse-internal", "radhouse-browser-control"}
    assert set(services["radhouse-browser"]["networks"]) == {"radhouse-browser-control", "radhouse-browser-egress-net"}
    assert set(services["radhouse-browser-egress"]["networks"]) == {"radhouse-browser-egress-net", "radhouse-egress"}

    # Named UID-1000 volumes for state/secrets/profiles (no host-owned ./state bind mounts).
    assert {"radhouse_web_state", "radhouse_secrets", "hermes_home", "radhouse_sidecar_state", "radhouse_browser_state", "radhouse_plugin_sock"} <= set(volumes)
    for svc_name, svc in services.items():
        for vol in svc.get("volumes", []):
            assert not vol.startswith("./state"), f"{svc_name} still uses host ./state bind mount: {vol}"

    # Sidecar Track B auto-wiring env vars.
    sidecar_env = services["radhouse-sidecar"]["environment"]
    assert sidecar_env["RADHOUSE_WEB_CALLBACK_ORIGIN"] == "http://radhouse-web:8090"
    assert str(sidecar_env["RADHOUSE_ALLOW_INTERNAL_HTTP"]) == "1"
    assert sidecar_env["RADHOUSE_BROWSER_NETWORK_KIND"] == "container-browser-v1"
    assert sidecar_env["RADHOUSE_BROWSER_ENDPOINT"] == "http://radhouse-browser:8080"
    assert sidecar_env["RADHOUSE_BROWSER_SERVICE_TOKEN_FILE"] == "/run/radhouse-secrets/browser_service_token"
    assert sidecar_env["RADHOUSE_SIDECAR_STATE_DIR"] == "/state/sidecar"

    # Browser seccomp + no-new-privileges.
    browser_sec = services["radhouse-browser"]["security_opt"]
    assert services["radhouse-browser"]["cap_drop"] == ["ALL"]
    assert not services["radhouse-browser"].get("cap_add")
    assert not services["radhouse-browser"].get("privileged")
    assert "no-new-privileges:true" in browser_sec
    assert "seccomp:./runtime/selkies/seccomp-chromium.json" in browser_sec

    if shutil.which("docker"):
        result = subprocess.run(
            ["docker", "compose", "config", "--quiet"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr


def test_quickstart_never_passes_secrets_via_argv_and_env_example_aligned() -> None:
    script = (REPO_ROOT / "scripts" / "quickstart.sh").read_text(encoding="utf-8")
    assert "umask 077" in script
    assert "mktemp" in script
    assert "chmod 0600" in script
    for forbidden_argv_flag in (
        "--hermes-bearer",
        "--sidecar-bearer",
        "--encryption-key",
        "--password",
        "--totp-secret",
        "RADHOUSE_OWNER_PASSWORD=",
        "RADHOUSE_HERMES_BEARER=\"$",
        "RADHOUSE_SIDECAR_BEARER=\"$",
    ):
        assert forbidden_argv_flag not in script, f"quickstart.sh must not pass secrets in argv: {forbidden_argv_flag}"

    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    for var in (
        "RADHOUSE_AUTH_ENCRYPTION_KEY=",
        "RADHOUSE_HERMES_BEARER=",
        "RADHOUSE_SIDECAR_BEARER=",
        "RADHOUSE_BROWSER_SERVICE_TOKEN=",
    ):
        assert var in env_example
