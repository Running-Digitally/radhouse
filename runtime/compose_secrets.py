"""Provision per-service secrets on first Compose start. Never print values."""
import os
from pathlib import Path
import secrets
import stat


def provision(path, variable):
    directory = path.parent.lstat()
    if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid():
        raise ValueError("invalid_secret_directory")
    path.parent.chmod(0o700)
    configured = os.getenv(variable, "").strip()
    if configured in ("REPLACE_WITH_RANDOM_TOKEN", "replace-before-start"):
        configured = ""
    if not configured and path.exists():
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or len(path.read_text().strip()) < 24):
            raise ValueError("invalid_service_secret")
        path.chmod(0o600)
        return
    value = configured or secrets.token_urlsafe(36)
    if len(value) < 24 or not all("!" <= c <= "~" for c in value):
        raise ValueError("invalid_service_secret")
    tmp = path.with_name("." + secrets.token_hex(16))
    try:
        with tmp.open("x") as stream:
            stream.write(value + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    os.umask(0o077)
    provision(Path("/run/radhouse-secrets/browser_service_token"), "RADHOUSE_BROWSER_SERVICE_TOKEN")
    provision(Path("/run/radhouse-model/token"), "RADHOUSE_HERMES_BEARER")
    provision(Path("/run/radhouse-control/token"), "RADHOUSE_SIDECAR_BEARER")
