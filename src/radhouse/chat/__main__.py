"""CLI entry point for Radhouse chat bootstrap (`init-owner`) and serving."""
from __future__ import annotations

import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import secrets
import stat
import sys

from cryptography.fernet import Fernet
import pyotp

from radhouse.auth.local import LocalAuthError, LocalAuthService, provision_local_user


def _write_private_json(path: Path, payload: dict, *, force: bool = False) -> None:
    path = path.absolute()
    if path.exists() or path.is_symlink():
        if not force:
            raise LocalAuthError("chat_config_already_exists")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise LocalAuthError("chat_config_requires_private_regular_file")
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_existing_key(config_path: Path) -> str | None:
    if not config_path.is_file() or config_path.is_symlink():
        return None
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
        key = data.get("auth_encryption_key")
        return key if isinstance(key, str) and key else None
    except (OSError, ValueError):
        return None


def _resolve_password(args: argparse.Namespace) -> str:
    if args.password is not None:
        return args.password
    if args.password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    env_pw = os.environ.get("RADHOUSE_OWNER_PASSWORD")
    if env_pw:
        return env_pw
    if not sys.stdin.isatty():
        raise LocalAuthError("owner_password_required")
    first = getpass("Owner password (14+ characters): ")
    confirm = getpass("Confirm owner password: ")
    if first != confirm:
        raise LocalAuthError("password_confirmation_mismatch")
    return first


def _parse_additional_origins(cli_values: list[str] | None) -> list[str]:
    values = list(cli_values or [])
    if not values:
        raw = os.environ.get("RADHOUSE_ADDITIONAL_ORIGINS", "").strip()
        if raw:
            values = [item.strip() for item in raw.split(",") if item.strip()]
    return values


def cmd_init_owner(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir or os.environ.get("RADHOUSE_STATE_DIR", "./state")).absolute()
    state_dir.mkdir(parents=True, exist_ok=True)
    if state_dir.lstat().st_uid == os.getuid():
        os.chmod(state_dir, 0o700)

    config_path = Path(args.config_out or os.environ.get("RADHOUSE_CHAT_CONFIG") or (state_dir / "chat.json")).absolute()
    if not args.force and (config_path.exists() or config_path.is_symlink()):
        raise LocalAuthError("chat_config_already_exists")
    auth_db = Path(args.auth_db or (state_dir / "auth.sqlite3")).absolute()
    transcript_db = Path(args.transcript_db or (state_dir / "chat.sqlite3")).absolute()

    username = (args.username or os.environ.get("RADHOUSE_OWNER_USERNAME") or "owner").strip().lower()
    principal_id = (args.principal_id or os.environ.get("RADHOUSE_OWNER_ID") or username).strip()
    origin = (args.origin or os.environ.get("RADHOUSE_ORIGIN") or "http://127.0.0.1:8090").strip()
    additional_origins = _parse_additional_origins(args.additional_origin)
    hermes_endpoint = (args.hermes_endpoint or os.environ.get("RADHOUSE_HERMES_ENDPOINT") or "http://hermes-v1:8642").strip()
    hermes_bearer = args.hermes_bearer or os.environ.get("RADHOUSE_HERMES_BEARER") or secrets.token_urlsafe(32)
    sidecar_endpoint = (args.sidecar_endpoint or os.environ.get("RADHOUSE_SIDECAR_ENDPOINT") or "").strip()
    sidecar_bearer = (args.sidecar_bearer or os.environ.get("RADHOUSE_SIDECAR_BEARER") or "").strip()
    if sidecar_endpoint and not sidecar_bearer:
        sidecar_bearer = secrets.token_urlsafe(32)

    encryption_key = (
        args.encryption_key
        or os.environ.get("RADHOUSE_AUTH_ENCRYPTION_KEY")
        or (_read_existing_key(config_path) if args.force else None)
        or Fernet.generate_key().decode("ascii")
    )
    password = _resolve_password(args)
    totp_required = not args.no_totp
    totp_secret = args.totp_secret or os.environ.get("RADHOUSE_OWNER_TOTP_SECRET")
    if totp_required and not totp_secret:
        totp_secret = pyotp.random_base32()

    # Validate origin & key before mutating files on disk.
    LocalAuthService(
        auth_db,
        encryption_key=encryption_key,
        expected_origin=origin,
        additional_origins=additional_origins,
        secure_cookie=origin.startswith("https://"),
    )

    provision_local_user(
        auth_db,
        encryption_key=encryption_key,
        principal_id=principal_id,
        username=username,
        role=args.role,
        password=password,
        totp_secret=totp_secret,
        totp_required=totp_required,
        project_id=args.project_id,
    )

    config: dict = {
        "auth_db_path": str(auth_db),
        "auth_encryption_key": encryption_key,
        "origin": origin,
        "owner_id": principal_id,
        "hermes_endpoint": hermes_endpoint,
        "hermes_bearer": hermes_bearer,
        "transcript_path": str(transcript_db),
        "document_access_enabled": args.document_access_enabled,
        "browser_enabled": args.browser_enabled,
        "browser_streaming_enabled": args.browser_streaming_enabled,
    }
    if additional_origins:
        config["additional_origins"] = additional_origins
    if sidecar_endpoint:
        config["sidecar_endpoint"] = sidecar_endpoint
        config["sidecar_bearer"] = sidecar_bearer
    if not origin.startswith("https://"):
        config["secure_cookie"] = False

    _write_private_json(config_path, config, force=args.force)

    otpauth_uri = (
        pyotp.TOTP(totp_secret).provisioning_uri(name=username, issuer_name="Radhouse")
        if totp_secret
        else None
    )
    summary = {
        "status": "initialized",
        "username": username,
        "principal_id": principal_id,
        "origin": origin,
        "auth_db_path": str(auth_db),
        "config_path": str(config_path),
        "totp_required": totp_required,
    }
    if totp_secret:
        summary["totp_secret"] = totp_secret
        summary["otpauth_uri"] = otpauth_uri

    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(f"Radhouse owner initialized: {username} (principal: {principal_id})")
        print(f"  Auth DB (0600): {auth_db}")
        print(f"  Config  (0600): {config_path}")
        print(f"  Origin:         {origin}")
        if totp_secret:
            print(f"  TOTP Secret:    {totp_secret}")
            print(f"  TOTP URI:       {otpauth_uri}")
            print("  Add this secret to your authenticator app (1Password, Bitwarden, Aegis, etc.) before signing in.")
        else:
            print("  TOTP:           disabled (--no-totp)")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    if args.config:
        os.environ["RADHOUSE_CHAT_CONFIG"] = str(Path(args.config).absolute())
    uvicorn.run(
        "radhouse.chat.main:app_factory",
        factory=True,
        host=args.host,
        port=args.port,
        log_level=args.log_level,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="radhouse-chat",
        description="Radhouse self-hosted workspace bootstrap and server CLI.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser(
        "init-owner",
        help="Bootstrap a 0600 SQLite auth.sqlite3 owner account and mode-0600 chat.json.",
    )
    init.add_argument("--state-dir", help="Private state directory (default: $RADHOUSE_STATE_DIR or ./state)")
    init.add_argument("--auth-db", help="Explicit path to auth.sqlite3")
    init.add_argument("--transcript-db", help="Explicit path to chat.sqlite3")
    init.add_argument("--config-out", help="Explicit path to chat.json")
    init.add_argument("--username", help="Owner username (3-64 lowercase chars; default: owner)")
    init.add_argument("--principal-id", help="Owner principal ID (default: same as username)")
    init.add_argument("--role", default="admin", choices=("admin", "operator", "viewer"))
    init.add_argument("--project-id", default="personal", help="Initial project identifier")
    init.add_argument("--password", help="Owner password (14+ chars; prefer env RADHOUSE_OWNER_PASSWORD or interactive)")
    init.add_argument("--password-stdin", action="store_true", help="Read owner password from stdin")
    init.add_argument("--totp-secret", help="Explicit Base32 TOTP secret (auto-generated if omitted)")
    init.add_argument("--no-totp", action="store_true", help="Disable TOTP requirement (local dev only)")
    init.add_argument("--origin", help="Primary web origin (default: http://127.0.0.1:8090)")
    init.add_argument("--additional-origin", action="append", help="Additional HTTPS origin (repeatable)")
    init.add_argument("--hermes-endpoint", help="Hermes v1.0 gateway URL (default: http://hermes-v1:8642)")
    init.add_argument("--hermes-bearer", help="Hermes gateway bearer token (auto-generated if omitted)")
    init.add_argument("--sidecar-endpoint", help="Radhouse sidecar URL (e.g. http://radhouse-sidecar:8643)")
    init.add_argument("--sidecar-bearer", help="Radhouse sidecar bearer token")
    init.add_argument("--encryption-key", help="Fernet key for TOTP encryption (auto-generated if omitted)")
    init.add_argument("--document-access-enabled", action=argparse.BooleanOptionalAction, default=True)
    init.add_argument("--browser-enabled", action=argparse.BooleanOptionalAction, default=True)
    init.add_argument("--browser-streaming-enabled", action=argparse.BooleanOptionalAction, default=True)
    init.add_argument("--force", action="store_true", help="Overwrite existing chat.json and rotate owner credentials")
    init.add_argument("--json", action="store_true", help="Emit JSON enrollment output")

    serve = subparsers.add_parser("serve", help="Run the Radhouse web workspace server.")
    serve.add_argument("--config", help="Path to mode-0600 chat.json (sets RADHOUSE_CHAT_CONFIG)")
    serve.add_argument("--host", default=os.environ.get("RADHOUSE_WEB_HOST", "127.0.0.1"))
    serve.add_argument("--port", type=int, default=int(os.environ.get("RADHOUSE_WEB_PORT", "8090")))
    serve.add_argument("--log-level", default="info")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init-owner":
            return cmd_init_owner(args)
        if args.command == "serve":
            return cmd_serve(args)
    except LocalAuthError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
