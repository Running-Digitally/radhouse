"""Owner-selected installed extensions. Never import or execute an installed plugin."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import runpy
from threading import Lock
from types import SimpleNamespace

checks = SimpleNamespace(**runpy.run_path(str(Path(__file__).with_name("marketplace_grants.py"))))
_LOCK = Lock()
_DELEGATION = "advanced-delegation"
_ROUTE_PIN = "610da681bc9d1ce86b7ce600ace33d3e614d09c9"
_ROUTE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:+-]{0,159}")
_PROTECTED = re.compile(
    r"credential|secret|token|passw|private|key|auth|oauth|cookie|session|bearer|grant|scope|permission|"
    r"allow|enable|disable|override|exec|shell|path|script|command|host|endpoint|url|proxy|webhook|"
    r"socket|relay|destination|channel|recipient|send|callback|admin|security|capabilit|policy|environment", re.I)


def _revision(value):
    raw = json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _valid_text(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[\w .,+%-]{1,100}", value))


def _fields(schema, saved):
    result = {}
    for key, spec in schema.items():
        if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", key)
                or _PROTECTED.search(key) or key.lower() in {"plugins", "model", "settings", "env"}
                or not isinstance(spec, dict) or any(spec.get(k) for k in ("secret", "password", "sensitive", "env"))):
            continue
        kind = str(spec.get("type", "str")).lower()
        if kind not in {"int", "integer", "number", "float", "str", "string", "bool", "boolean"}:
            continue
        field = {"type": kind, "configured": key in saved}
        choices = spec.get("choices", spec.get("enum"))
        if choices is not None:
            if not isinstance(choices, list) or not 1 <= len(choices) <= 24 or not all(map(_valid_text, choices)):
                continue
            field["choices"] = choices
        # Never echo arbitrary current strings or manifest instructions to the model.
        current = saved.get(key, spec.get("default"))
        if type(current) in (bool, int, float) or choices and current in choices:
            field["value"] = current
        result[key] = field
    return result


def _check_value(field, spec, value):
    if isinstance(value, str):
        from agent.redact import redact_for_egress
        if not _valid_text(value) or redact_for_egress(value) != value:
            raise ValueError
    elif type(value) in (int, float):
        if not math.isfinite(value) or not spec.get("minimum", -1_000_000) <= value <= spec.get("maximum", 1_000_000):
            raise ValueError
        if field["type"] in {"int", "integer"} and type(value) is not int:
            raise ValueError
    elif type(value) is not bool:
        raise ValueError
    if "choices" in field and value not in field["choices"]:
        raise ValueError


def _routes(config):
    section = config.get("delegation", {})
    model_map = section.get("backends", {}).get("model_map", {})
    options = model_map.get("options", [])
    if not isinstance(options, list) or len(options) > 64:
        raise ValueError
    # Custom servers, key-bearing entries and profile routes are never selectable.
    routes = []
    for row in options:
        if (set(row) != {"name", "provider", "model", "description"}
                or not _ROUTE.fullmatch(row["name"]) or not _ID.fullmatch(row["provider"])
                or not _ID.fullmatch(row["model"])):
            raise ValueError
        routes.append({k: row[k] for k in ("name", "provider", "model")})
    mode = section.get("backend") or "default"
    if mode not in ("model_map", "default"):
        raise ValueError
    return {"backend": mode, "routes": routes, "default": model_map.get("default") or ""}


def _save_route(config, name, value, current):
    from hermes_cli import managed_scope
    from hermes_cli.plugins_state import _locked_plugin_state

    if (config.is_managed() or any(managed_scope.is_key_managed(key)
            for key in ("delegation", "delegation.backend", "delegation.backends.model_map",
                        "delegation.backends.model_map.options", "delegation.backends.model_map.default"))):
        raise ValueError
    path = config.get_config_path()
    with _locked_plugin_state(path), config._CONFIG_LOCK:
        raw = config.read_user_config_raw()
        if _routes(raw) != current:
            raise ValueError
        section = raw.setdefault("delegation", {})
        block = section.setdefault("backends", {}).setdefault("model_map", {})
        options = block.setdefault("options", [])
        if name == "backend":
            if value != "default" and (value != "model_map" or not options):
                raise ValueError
            section["backend"] = value
        elif name == "default":
            if not any(row["name"] == value for row in options):
                raise ValueError
            block["default"] = value
        elif name == "route":
            if (not isinstance(value, dict) or set(value) != {"name", "provider", "model", "description"}
                    or not _ROUTE.fullmatch(value["name"]) or not _ID.fullmatch(value["provider"])
                    or not _ID.fullmatch(value["model"]) or not _valid_text(value["description"])):
                raise ValueError
            from agent.redact import redact_for_egress
            from approval.threat_patterns import scan_for_threats
            if (scan_for_threats(value["description"], scope="strict")
                    or redact_for_egress(value["description"]) != value["description"]):
                raise ValueError
            matches = [i for i, row in enumerate(options) if row["name"] == value["name"]]
            if len(matches) > 1 or (not matches and len(options) >= 64):
                raise ValueError
            if matches:
                options[matches[0]] = value
            else:
                options.append(value)
        else:
            raise ValueError
        config.atomic_config_write(path, raw)
        if config.read_user_config_raw().get("delegation") != section:
            raise ValueError


def _apply(home, row, edit):
    from hermes_cli import config
    from hermes_cli.plugins_settings.fields import save_plugin_settings

    if config.get_config_path() != home / "config.yaml":
        raise ValueError
    metadata = checks._read(home, "plugins", ".install-metadata.json")
    key = checks._installed_key(row["name"], row["sha"], row, metadata)
    manifest = checks._read(home, "plugins", key, "plugin.yaml")
    checks._safe_surface(row, manifest)
    if manifest.get("name") != key or os.path.lexists(home / "plugins" / key / "plugin.json"):
        raise ValueError
    raw = checks._read(home, "config.yaml")
    plugins = raw["plugins"]
    checks._settings(plugins, key)
    if ("radhouse" not in checks._names(plugins, "enabled") or "radhouse" in checks._names(plugins, "disabled")
            or plugins.get("entries", {}).get("radhouse", {}).get("enabled", True) is not True):
        raise ValueError
    saved = plugins.get("entries", {}).get(key, {}).get("settings", {})
    fields = _fields(manifest.get("config_schema", {}), saved)
    info = {"plugin": row["name"], "version": row["sha"], "fields": fields}
    if key == row["name"] == _DELEGATION and row["sha"] == _ROUTE_PIN:
        info["delegation"] = _routes(raw)
    info["revision"] = _revision([info, {k: saved[k] for k in fields if k in saved}])
    if edit["action"] == "inspect":
        return info
    if edit["action"] != "save" or edit.get("revision") != info["revision"]:
        return {"error": "stale_plugin_settings"}
    name, value = edit["key"], edit["value"]
    if "delegation" in info:
        _save_route(config, name, value, info["delegation"])
    elif name in fields:
        _check_value(fields[name], manifest["config_schema"][name], value)
        if save_plugin_settings(key, home / "plugins" / key, {name: value}) != [name]:
            raise ValueError
        stored = checks._read(home, "config.yaml")["plugins"]["entries"][key]["settings"][name]
        if type(stored) is not type(value) or stored != value:
            raise ValueError
    else:
        return {"error": "setting_unavailable"}
    return {"plugin": row["name"], "state": "saved", "key": name, "reload_may_be_required": True}


def handle(body, catalog):
    try:
        with _LOCK:
            home = Path(os.environ["HERMES_HOME"])
            if not home.is_absolute() or home.resolve(strict=True) != home:
                raise ValueError
            row, = [r for r in catalog if r["name"] == body["name"]]
            return _apply(home, row, body["edit"])
    except Exception:
        # Never return native exceptions, raw config, account identifiers or credentials.
        return {"error": "plugin_settings_unavailable"}
