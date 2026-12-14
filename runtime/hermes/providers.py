"""Provider setup inside the stock Hermes container. Keep credentials in Hermes."""

import argparse
import hashlib
import ipaddress
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from typing import NamedTuple


class Connection(NamedTuple):
    provider: str
    model: str
    auth: str


CONNECTIONS = {
    "chatgpt": Connection("openai-codex", "gpt-6-sol", "oauth"),
    "openai": Connection("openai-api", "gpt-6.2-sol", "api-key"),
    "google-ultra": Connection("google-ai-ultra", "gemini-4-hydrogen", "oauth"),
    "gemini": Connection("gemini", "gemini-4-hydrogen", "api-key"),
    "nous": Connection("nous", "openai/gpt-5.4-mini", "oauth"),
    "grok": Connection("xai-oauth", "grok-4.6", "oauth"),
    "copilot": Connection("copilot", "gpt-5.4", "oauth"),
    "openrouter": Connection("openrouter", "openai/gpt-5.4-mini", "api-key"),
    "anthropic": Connection("anthropic", "claude-sonnet-4-6", "api-key"),
}

_PROVIDERS = {c.provider for c in CONNECTIONS.values()}
_MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:-]*(?:/[a-zA-Z0-9][a-zA-Z0-9._:-]*)?")
_ULTRA_MODELS = {"gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon",
                 "gemini-3.5-flash-lite", "gemini-flash-lite-latest"}
_ROUTE_ENV = {
    "openai-api": "OPENAI_BASE_URL",
    "openai-codex": "HERMES_CODEX_BASE_URL",
    "gemini": "GEMINI_BASE_URL",
    "anthropic": "ANTHROPIC_BASE_URL",
    "copilot": "COPILOT_API_BASE_URL",
    "nous": "NOUS_INFERENCE_BASE_URL",
    "openrouter": "OPENROUTER_BASE_URL",
}
_AUTH_ROUTE_ENV = {
    "nous": ("HERMES_PORTAL_BASE_URL", "NOUS_PORTAL_BASE_URL"),
    "xai-oauth": ("HERMES_XAI_BASE_URL", "XAI_BASE_URL"),
    "google-ai-ultra": ("HERMES_GOOGLE_DESKTOP_CONFIG_URL", "GOOGLE_OAUTH_CLIENT_ID",
                        "GOOGLE_OAUTH_CLIENT_SECRET"),
}


def _model_ok(provider, model):
    if (not isinstance(provider, str) or provider not in _PROVIDERS
            or not isinstance(model, str) or len(model) > 128):
        return False
    if not _MODEL.fullmatch(model) or ".." in model or re.search(
            r"(?i)(?:^|/)(?:sk-|AIza|gh[pousr]_|github_pat_|eyJ)", model):
        return False
    if provider == "google-ai-ultra":
        return model in _ULTRA_MODELS
    if provider in {"openai-api", "openai-codex"}:
        return model.startswith(("gpt-", "o1", "o3", "o4", "codex-")) and "/" not in model
    if provider == "gemini":
        return model.startswith(("gemini-", "gemma-")) and "/" not in model
    return provider in {"nous", "openrouter"} or "/" not in model


def _config():
    return Path(os.environ["HERMES_HOME"]) / "config.yaml"


def _read():
    from ruamel.yaml import YAML

    fd = os.open(_config(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 2**20:
            raise ValueError("invalid_hermes_configuration")
        try:
            config = YAML(typ="safe").load(stream)
        except Exception:
            raise ValueError("invalid_hermes_configuration") from None
    if not isinstance(config, dict):
        raise ValueError("invalid_hermes_configuration")
    return config


_LAN = tuple(ipaddress.ip_network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_LOCAL = re.compile(r"rh-local-[0-9a-f]{16}")
_LOCAL_URL = re.compile(r"(https?)://([0-9.]+|host\.docker\.internal)(?::([1-9][0-9]{0,4}))?(?:/v1(?:/models)?)?/?")
_NO_KEY = "local-no-auth"


def local_url(value):
    """Only literal private LAN addresses or Docker's host alias, never arbitrary DNS."""
    match = _LOCAL_URL.fullmatch(value) if isinstance(value, str) and len(value) <= 128 else None
    if not match:
        raise ValueError("local_address")
    scheme, host, port = match.groups()
    if host != "host.docker.internal":
        try:
            address = ipaddress.IPv4Address(host)
        except ValueError:
            raise ValueError("local_address") from None
        if not any(address in net for net in _LAN):
            raise ValueError("local_address")
    number = int(port or 443)
    if not (1024 <= number <= 65535 or (scheme == "https" and number == 443)):
        raise ValueError("local_address")
    return f"{scheme}://{host}:{number}/v1"


def local_id(url):
    return "rh-local-" + hashlib.sha256(url.encode()).hexdigest()[:16]


def local_model(value):
    return (isinstance(value, str) and len(value) <= 128 and ".." not in value
            and bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]*(?:/[a-zA-Z0-9][a-zA-Z0-9._:-]*)*", value))
            and not re.search(r"(?i)(?:^|/)(?:sk-|AIza|gh[pousr]_|github_pat_|eyJ)", value))


def _managed(name, row):
    if not isinstance(name, str) or not _LOCAL.fullmatch(name) or not isinstance(row, dict):
        return False
    try:
        url = local_url(row.get("base_url"))
    except ValueError:
        return False
    fields = {"base_url", "api_key", "api_mode", "default_model", "models"}
    if row.get("discover_models") is False:
        fields.add("discover_models")
    return (name == local_id(url) and row.get("base_url") == url and set(row) == fields
            and local_model(row.get("default_model")) and isinstance(row.get("api_key"), str)
            and row.get("api_mode") == "chat_completions")


def local_servers(config=None):
    routes = (_read() if config is None else config).get("providers")
    if not isinstance(routes, dict):
        return []
    return [{"provider": "custom:" + name, "address": row["base_url"],
             "model": row["default_model"], "requires_key": row["api_key"] != _NO_KEY}
            for name, row in routes.items() if _managed(name, row)]


def local_credentials(address, key, saved):
    url = local_url(address)
    name = local_id(url)
    routes = _read().get("providers") or {}
    if not isinstance(routes, dict) or (name in routes and not _managed(name, routes[name])):
        raise ValueError("check_provider_config")
    if saved:
        if saved != "custom:" + name or name not in routes or routes[name]["base_url"] != url:
            raise ValueError("local_address")
        key = key or routes[name]["api_key"]
    if not isinstance(key, str) or (key and ("$" in key or not re.fullmatch(r"[!-~]{1,2048}", key))):
        raise ValueError("invalid_request")
    return url, key or _NO_KEY


def status():
    """Report configured defaults only. Never read auth.json, key stores or account labels."""
    config = _read()
    model = config.get("model")
    provider = model.get("provider") if isinstance(model, dict) else None
    name = model.get("default") if isinstance(model, dict) else None
    if any(row["provider"] == provider and row["model"] == name for row in local_servers(config)):
        return {"provider": provider, "model": name}
    if not isinstance(provider, str) or provider not in _PROVIDERS:
        provider = None
    return {"provider": provider, "model": name if _model_ok(provider, name) else None}


def _check(config, provider, model, local=None):
    if local is not None:
        url, key, models = local
        if (url != local_url(url) or provider != "custom:" + local_id(url)
                or not local_model(model) or model not in models or not all(map(local_model, models))
                or not re.fullmatch(r"[!-~]{1,2048}", key)):
            raise ValueError("invalid_provider_or_model")
    elif not _model_ok(provider, model):
        raise ValueError("invalid_provider_or_model")
    current = config.get("model")
    if current is not None and not isinstance(current, (str, dict)):
        raise ValueError("invalid_hermes_configuration")
    # Stock endpoints only. Refuse to forward a newly enrolled account to a proxy or
    # silently erase a self-hoster's existing inline credentials or custom route.
    for block in (config, current if isinstance(current, dict) else {}):
        if any(block.get(k) for k in ("base_url", "api_base", "api_key", "key_env", "key_cmd")):
            raise ValueError("custom_route_requires_manual_setup")
    overrides = config.get("providers") or {}
    env_name = _ROUTE_ENV.get(provider)
    if (not isinstance(overrides, dict) or overrides.get(provider) or (env_name and os.getenv(env_name))
            or any(os.getenv(key) for key in _AUTH_ROUTE_ENV.get(provider, ()))):
        raise ValueError("custom_route_requires_manual_setup")
    auth = config.get("auth") or {}
    if not isinstance(auth, dict):
        raise ValueError("invalid_hermes_configuration")
    if provider == "openai-codex" and str(auth.get("codex_login_flow")).strip().lower() == "browser":
        raise ValueError("device_code_flow_required")


def preflight(provider, model):
    _check(_read(), provider, model)


def activate(provider, model, *, local=None, pin_catalog=False):
    """Persist the route and model together after successful Hermes enrollment."""
    import fcntl

    from ruamel.yaml import YAML

    path = _config()
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        config = _read()
        _check(config, provider, model, local)
        if local is not None:
            url, key, models = local
            name = local_id(url)
            routes = config.get("providers") or {}
            if name in routes and not _managed(name, routes[name]):
                raise ValueError("custom_route_requires_manual_setup")
            if name not in routes and len(local_servers(config)) >= 32:
                raise ValueError("local_limit")
            routes[name] = {"base_url": url, "api_key": key, "api_mode": "chat_completions",
                            "default_model": model, "models": {m: {} for m in models}}
            if pin_catalog:
                routes[name]["discover_models"] = False
            config["providers"] = routes
        previous = config.get("model")
        updated = dict(previous) if isinstance(previous, dict) else {}
        if updated.get("provider") != provider:
            updated.pop("api_mode", None)
        if updated.get("provider") != provider or updated.get("default") != model:
            updated.pop("context_length", None)
        for key in ("model", "name"):
            updated.pop(key, None)
        updated.update(provider=provider, default=model)
        config.pop("provider", None)
        config.update(model=updated, fallback_providers=[])
        buf = io.StringIO()
        YAML(typ="safe").dump(config, buf)
        if len(buf.getvalue().encode()) > 2**20:
            raise ValueError("invalid_hermes_configuration")
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".radhouse-provider-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(buf.getvalue())
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
            os.fsync(directory)
        finally:
            Path(tmp).unlink(missing_ok=True)
    finally:
        os.close(directory)
    return {"provider": provider, "model": model}


def auth_command(provider):
    connection = next(c for c in CONNECTIONS.values() if c.provider == provider)
    cmd = ["hermes", "auth", "add", provider, "--type", connection.auth, "--label", "radhouse"]
    if connection.auth == "oauth":
        cmd.append("--no-browser")
    if provider not in {"google-ai-ultra", "copilot"}:
        cmd.extend(["--priority", "0"])
    return cmd


def _google_login(cmd):
    # The official plugin treats cancellation as a handled command (exit 0).
    # Its headless callback reader needs a TTY. Disable echo for the pasted URL.
    import termios

    fd = sys.stdin.fileno()
    attrs = termios.tcgetattr(fd)
    hidden = list(attrs)
    hidden[3] &= ~termios.ECHO
    success = False
    try:
        termios.tcsetattr(fd, termios.TCSANOW, hidden)
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True,
                              env={**os.environ, "PYTHONUNBUFFERED": "1"}) as child:
            for line in child.stdout:
                if line.startswith("Signed in to Google AI Ultra plan"):
                    success = True
                else:
                    print(line, end="", flush=True)
            return child.wait() == 0 and success
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, attrs)


def connect(name, model=None):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("interactive_terminal_required")
    plan = CONNECTIONS[name]
    model = model or plan.model
    preflight(plan.provider, model)
    print(f"Hermes will add a {plan.provider} credential and select {model}.")
    if name == "google-ultra":
        print("Google's pilot runs through January 9, 2027 for eligible personal Ultra subscribers. "
              "Renew after seven days. Google may use prompts, "
              "context and answers for model improvement and human review. Avoid private material.")
        print("Read https://ai.google.dev/gemini-api/terms#unpaid-services before continuing.")
        print("After approval, paste the entire loopback callback URL here. Input will be hidden.")
    elif plan.auth == "api-key":
        print("API usage is billed by the provider. Paste a key only at the masked Hermes prompt.")
    elif name == "copilot":
        print("This requires the separately reviewed GitHub Copilot community plugin.")
    elif name == "nous":
        print("Choose no if prompted to import an existing login to start a fresh device sign-in.")
    if input("Continue? [y/N] ").strip().lower() not in {"y", "yes"}:
        raise ValueError("cancelled")
    cmd = auth_command(plan.provider)
    success = _google_login(cmd) if name == "google-ultra" else subprocess.run(cmd).returncode == 0
    if not success:
        raise ValueError("credential_setup_incomplete")
    return activate(plan.provider, model)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("status").add_argument("--json", action="store_true")
    add = sub.add_parser("connect")
    add.add_argument("name", choices=CONNECTIONS)
    add.add_argument("--model")
    select = sub.add_parser("activate")
    select.add_argument("provider", choices=sorted(_PROVIDERS))
    select.add_argument("model")
    args = parser.parse_args(argv)
    try:
        if args.action == "connect":
            result = connect(args.name, args.model)
        elif args.action == "activate":
            result = activate(args.provider, args.model)
        else:
            result = status()
    except (ValueError, OSError, EOFError, KeyboardInterrupt) as exc:
        detail = str(exc) if isinstance(exc, ValueError) and re.fullmatch("[a-z_]+", str(exc)) else "setup_failed"
        print(f"Provider setup stopped ({detail}).", file=sys.stderr)
        return 1
    if getattr(args, "json", False):
        print(json.dumps(result))
    else:
        print("Configured default", result["provider"] or "automatic", result["model"] or "(unspecified)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
