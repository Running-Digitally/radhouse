"""Discover enrolled native engines; expose no endpoint or credential material."""
import asyncio
import ast
from copy import deepcopy
from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import inspect
from pathlib import Path
import re
from threading import Lock
from types import FunctionType
import time

SCHEMA = "radhouse.inference.v1"
CACHE_SECONDS = 60
OPENAI_MODELS = {
    "gpt-6-astra": "GPT-6 Astra",
    "gpt-6.1-terra": "GPT-6.1 Terra",
    "gpt-6.1-sol": "GPT-6.1 Sol",
}
OPENAI_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def _openai_responses(engine):
    # This is a qualified route, not a general Responses/proxy allowlist.
    return (engine.provider == "custom:openai" and engine.wire_kind == "custom"
        and engine.base_url.rstrip("/") == "https://api.openai.com/v1"
        and engine.api_mode == "codex_responses" and not engine.headers)


def _openai_thinking(model):
    # Official model guide, verified 2026-11-02. /models proves account visibility,
    # but does not publish reasoning metadata. Ultra is a harness mode, not API effort.
    return {"state": "supported", "choices": list(OPENAI_EFFORTS),
        "can_disable": model == "gpt-6.1-terra", "can_enable": False}


def _normalize_hermes_reasoning(caps):
    if not isinstance(caps, dict):
        return {"state": "unknown", "choices": [], "can_disable": False, "can_enable": False}
    allowed_efforts = {"minimal", "low", "medium", "high", "xhigh", "max"}
    # Real upstream Hermes v1.0.0 flat capability shape:
    # {"fast": bool, "reasoning": bool, "reasoning_efforts": [...], "can_disable_reasoning": bool}
    if isinstance(caps.get("reasoning"), bool):
        if caps["reasoning"] is False:
            return {"state": "unsupported", "choices": [], "can_disable": False, "can_enable": False}
        raw_efforts = caps.get("reasoning_efforts") or []
        if not isinstance(raw_efforts, list):
            raw_efforts = []
        choices = list(dict.fromkeys(
            item.strip().lower()
            for item in raw_efforts
            if isinstance(item, str) and item.strip().lower() in allowed_efforts
        ))
        if isinstance(caps.get("can_disable_reasoning"), bool):
            can_disable = caps["can_disable_reasoning"]
        else:
            lowered = {item.strip().lower() for item in raw_efforts if isinstance(item, str)}
            can_disable = bool(lowered & {"none", "off"})
        can_enable = bool(caps.get("can_enable_reasoning", False)) if isinstance(caps.get("can_enable_reasoning"), bool) else False
        return {"state": "supported", "choices": choices, "can_disable": can_disable, "can_enable": can_enable}
    # Legacy nested reasoning dict compatibility:
    reasoning = caps.get("reasoning") if isinstance(caps.get("reasoning"), dict) else caps
    if reasoning.get("supported") is False or reasoning.get("supports_reasoning") is False:
        return {"state": "unsupported", "choices": [], "can_disable": False, "can_enable": False}
    if reasoning.get("supported") is True or reasoning.get("supports_reasoning") is True:
        raw_efforts = reasoning.get("efforts") or reasoning.get("supported_efforts") or reasoning.get("choices") or reasoning.get("reasoning_efforts") or []
        if not isinstance(raw_efforts, list):
            raw_efforts = []
        choices = [
            str(item).strip().lower()
            for item in raw_efforts
            if isinstance(item, str) and item.strip().lower() in allowed_efforts
        ]
        choices = list(dict.fromkeys(choices))
        lowered = {item.strip().lower() for item in raw_efforts if isinstance(item, str)}
        can_disable = bool(reasoning.get("can_disable", reasoning.get("can_disable_reasoning", bool(lowered & {"none", "off"}))))
        can_enable = bool(reasoning.get("can_enable", False))
        return {"state": "supported", "choices": choices, "can_disable": can_disable, "can_enable": can_enable}
    return {"state": "unknown", "choices": [], "can_disable": False, "can_enable": False}


def normalize_hermes_model_options(payload, *, now=None):
    """Normalize stock Hermes v1.0.0 GET /api/model/options into radhouse.inference.v1."""
    checked = datetime.fromtimestamp(now if now is not None else time.time(), timezone.utc).isoformat()
    empty = {"schema": SCHEMA, "state": "unavailable", "checked_at": checked,
             "engine": None, "current_model": None, "engines": [], "models": []}
    if not isinstance(payload, dict):
        return empty
    providers = payload.get("providers")
    if not isinstance(providers, list):
        return empty
    current_provider = str(payload.get("provider") or "").strip() or None
    current_model = str(payload.get("model") or "").strip() or None
    # Include the active route even when the authenticated inventory exceeds the picker limit.
    ordered_providers = sorted(
        (row for row in providers if isinstance(row, dict)),
        key=lambda row: 0 if str(row.get("slug") or row.get("provider") or row.get("id") or "").strip() == current_provider else 1,
    )
    engines, models, seen_engines, seen_models = [], [], set(), set()
    for row in ordered_providers:
        slug = str(row.get("slug") or row.get("provider") or row.get("id") or "").strip()
        if not _identifier(slug) or slug in seen_engines:
            continue
        authenticated = row.get("authenticated")
        configured = row.get("configured")
        if (authenticated is False or (authenticated is None and configured is False)) and slug != current_provider:
            continue
        label = str(row.get("label") or row.get("display_name") or row.get("name") or slug).strip()
        if not _identifier(label):
            label = slug
        if re.fullmatch(r"(?:custom:)?rh-local-[a-f0-9]{16}", slug):
            label = "Local " + slug[-4:].upper()
        raw_models = row.get("models") or []
        if not isinstance(raw_models, list):
            raw_models = []
        caps_map = row.get("capabilities") if isinstance(row.get("capabilities"), dict) else {}
        row_default = str(row.get("default_model") or row.get("current_model") or (current_model if slug == current_provider else "") or "").strip()
        provider_models = []
        for entry in raw_models:
            model_id = entry.get("id") if isinstance(entry, dict) else entry
            if not _identifier(model_id) or (slug, model_id) in seen_models:
                continue
            seen_models.add((slug, model_id))
            model_label = entry.get("label") if isinstance(entry, dict) and _identifier(entry.get("label")) else model_id
            if isinstance(entry, dict):
                if isinstance(entry.get("capabilities"), dict):
                    model_caps = entry["capabilities"]
                elif "reasoning" in entry or "reasoning_efforts" in entry or "can_disable_reasoning" in entry:
                    model_caps = entry
                else:
                    model_caps = caps_map.get(model_id)
            else:
                model_caps = caps_map.get(model_id)
            provider_models.append({
                "provider": slug,
                "id": model_id,
                "label": model_label,
                "available": True,
                "reason": None,
                "thinking": _normalize_hermes_reasoning(model_caps),
            })
        if not row_default and provider_models:
            row_default = provider_models[0]["id"]
        if not _identifier(row_default):
            continue
        seen_engines.add(slug)
        available = bool(provider_models)
        engines.append({"id": slug, "label": label, "available": available, "current_model": row_default})
        if not provider_models:
            models.append({"provider": slug, "id": row_default, "label": row_default,
                           "available": False, "reason": "not_offered",
                           "thinking": {"state": "unknown", "choices": [], "can_disable": False, "can_enable": False}})
        else:
            models.extend(provider_models)
        if len(engines) >= 12:
            break
    if not engines:
        return empty
    primary = next((item for item in engines if item["id"] == current_provider), engines[0])
    default_model = current_model if _identifier(current_model) else primary["current_model"]
    state = "available" if any(row["available"] for row in models) else "unavailable"
    return {
        "schema": SCHEMA,
        "state": state,
        "checked_at": checked,
        "engine": {"id": primary["id"], "label": primary["label"]},
        "current_model": default_model,
        "engines": engines,
        "models": models,
    }


class HermesHttpInferenceCatalog:
    """Discover model options from stock unpatched Hermes v1.0.0 GET /api/model/options."""

    def __init__(self, fetch_options, *, clock=time.time, config=None):
        self.config = config
        self.revision = None
        self.fetch_options = fetch_options
        self.clock = clock
        self.lock = Lock()
        self.cached = None
        self.until = 0

    def options(self, *, refresh=False):
        with self.lock:
            now = self.clock()
            if self.config:
                try:
                    info = self.config.stat()
                    revision = (info.st_ino, info.st_mtime_ns)
                except OSError:
                    revision = None
                if revision != self.revision:
                    refresh = refresh or self.cached is not None
                    self.revision = revision
            if not refresh and self.cached is not None and now < self.until:
                return deepcopy(self.cached)
            try:
                raw = self.fetch_options(refresh=refresh)
                result = normalize_hermes_model_options(raw, now=now)
            except Exception:
                checked = datetime.fromtimestamp(now, timezone.utc).isoformat()
                result = {"schema": SCHEMA, "state": "unavailable", "checked_at": checked,
                          "engine": None, "current_model": None, "engines": [], "models": []}
            self.cached, self.until = result, now + CACHE_SECONDS
            return deepcopy(result)

    def admission_error(self, body):
        if not any(key in body for key in ("provider", "model", "model_options")):
            return None
        catalog = self.options()
        if catalog["state"] != "available" or catalog["engine"] is None:
            return "inference_catalog_unavailable"
        provider = body.get("provider") or catalog["engine"]["id"]
        engines = catalog.get("engines") or []
        if engines and not any(engine["id"] == provider and engine["available"] for engine in engines):
            return "inference_selection_changed"
        row = next(
            (item for item in catalog["models"]
             if item["id"] == body.get("model") and item.get("provider", catalog["engine"]["id"]) == provider),
            None,
        )
        if row is None or not row["available"]:
            return "inference_model_unavailable"
        if "model_options" not in body:
            return None
        return NativeInferenceCatalog._reasoning_error(body["model_options"], row["thinking"])


@dataclass(frozen=True)
class Engine:
    provider: str
    model: str
    label: str
    base_url: str = field(repr=False)
    api_key: object = field(default="", repr=False)
    api_mode: str = "chat_completions"
    headers: dict = field(default_factory=dict, repr=False)
    wire_kind: str | None = field(default=None, repr=False)
    config_identity: object = field(default=None, repr=False)
    identity_reader: object = field(default=None, repr=False)
    mode_reader: object = field(default=None, repr=False)


def _native_model_mode_reader(provider, base_url):
    """Use native model/host semantics without its optional models.dev fetch.

    A copied function namespace narrows just get_provider's network policy; the
    shared native module is unchanged, including under concurrent requests.
    """
    from hermes_cli.providers import determine_api_mode, get_provider
    scope = {**determine_api_mode.__globals__,
        "get_provider": lambda name: get_provider(name, allow_network=False)}
    bounded = FunctionType(determine_api_mode.__code__, scope, determine_api_mode.__name__, determine_api_mode.__defaults__)
    return lambda model: bounded(provider, base_url, model)


def _qualified_wire(profile):
    """Only pinned, qualified native serializers may turn metadata into controls."""
    import hermes_cli
    try:
        method = profile.build_api_kwargs_extras
        source = Path(inspect.getsourcefile(method)).resolve()
        bundled = Path(hermes_cli.__file__).resolve().parent.parent / "plugins/model-providers"
        for kind in ("custom", "lmstudio"):
            if source == bundled / kind / "__init__.py":
                return kind
    except (AttributeError, TypeError, ValueError):
        pass
    return None


def _config_identity(config, selectors):
    """Keep only relevant routing fields; never resolve auth or mutate config."""
    from hermes_cli.providers import custom_provider_aliases
    fields = ("enabled", "base_url", "url", "api", "api_mode", "transport", "openai_runtime",
        "command", "args", "extra_headers", "extra_body", "capabilities", "models")
    def pick(value):
        return {key: deepcopy(value[key]) for key in fields if key in value} if isinstance(value, dict) else {}
    model = config.get("model", {})
    identity = {"selector": model.get("provider") if isinstance(model, dict) else None,
        "model": pick(model), "providers": []}
    providers = config.get("providers", {})
    entries = list(providers.items()) if isinstance(providers, dict) else []
    legacy = config.get("custom_providers", [])
    if isinstance(legacy, list):
        entries += [(str(entry.get("provider_key") or entry.get("name") or ""), entry)
            for entry in legacy if isinstance(entry, dict)]
    normalized = {str(name or "").strip().lower() for name in selectors}
    for key, entry in entries:
        if not isinstance(entry, dict):
            continue
        aliases = custom_provider_aliases(str(entry.get("name") or key), str(key))
        if normalized.intersection(aliases):
            identity["providers"].append({"key": key, "fields": pick(entry)})
    return identity


def _identity_for_model(identity, model):
    selected = deepcopy(identity)
    for value in [selected["model"], *(entry["fields"] for entry in selected["providers"])]:
        models = value.get("models")
        if isinstance(models, dict):
            value["models"] = {model: models[model]} if model in models else {}
    return selected


def _requested_model(config, enrollment):
    if enrollment is not None:
        return enrollment["provider"], enrollment["model"]
    model = config.get("model", {})
    if not isinstance(model, dict):
        model = {"default": str(model or "")}
    return str(model.get("provider") or ""), str(model.get("default", model.get("name", "")) or "")


def _resolved_engine(provider, current, label, profile, runtime, identity, reader):
    base_url = str(runtime.get("base_url") or "")
    headers = runtime.get("extra_headers") or {}
    return Engine(provider, current, label, base_url,
        runtime.get("api_key") or "", str(runtime.get("api_mode") or "chat_completions"),
        dict(headers) if isinstance(headers, dict) else {}, _qualified_wire(profile), identity,
        reader, _native_model_mode_reader(provider, base_url))


def configured_engine(enrollment=None):
    from hermes_cli.config import load_config_readonly
    from hermes_cli.runtime_provider import resolve_runtime_provider
    from providers import get_provider_profile

    config = load_config_readonly()
    requested, current = _requested_model(config, enrollment)
    runtime = resolve_runtime_provider(requested=requested or None, target_model=current or None)
    # A named custom selector owns its endpoint; "auto" does not own an engine.
    provider = requested if requested and requested != "auto" else str(runtime.get("provider") or "")
    profile = get_provider_profile(str(runtime.get("provider") or provider))
    label = enrollment["label"] if enrollment is not None else (getattr(profile, "display_name", "") or provider)
    selectors = ((requested, provider) if runtime.get("provider") == "custom" and provider != "custom"
        else (requested, provider, runtime.get("provider")))
    identity = _engine_identity(config, selectors, enrollment)
    return _resolved_engine(provider, current, label, profile, runtime, identity,
        lambda: _engine_identity(load_config_readonly(), selectors, enrollment))



def _engine_identity(config, selectors, enrollment):
    identity = _config_identity(config, selectors)
    if enrollment is not None:
        # A named provider owns its route; unrelated default changes do not.
        identity.update(selector=enrollment["provider"], model={}, enrollment=[
            {key: row.get(key) for key in ("provider", "model")}
            for row in _enrollments(config) if row["provider"] == enrollment["provider"]])
    return identity


def _enrollments(config):
    value = config.get("radhouse_inference", {})
    if not isinstance(value, dict):
        raise ValueError("inference_enrollment_invalid")
    rows = value.get("providers", [])
    if not isinstance(rows, list) or len(rows) > 4:
        raise ValueError("inference_enrollment_invalid")
    checked, seen = [], set()
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"provider", "model", "label"}
                or not all(_identifier(row[key]) for key in row)
                or not row["provider"].startswith("custom:") or row["provider"] in seen):
            raise ValueError("inference_enrollment_invalid")
        identity = _config_identity(config, (row["provider"],))
        if len(identity["providers"]) != 1:
            raise ValueError("inference_provider_unregistered")
        seen.add(row["provider"])
        checked.append(dict(row))
    return checked



def _engine_target(config, enrollment=None):
    try:
        return configured_engine(enrollment)
    except Exception:
        # A credential/transport resolver failure belongs to this provider only.
        # Empty endpoints cannot be discovered or admitted and expose no errors.
        model = config.get("model", {})
        if not isinstance(model, dict):
            model = {"default": str(model or "")}
        row = enrollment or {"provider": str(model.get("provider") or "default"),
            "model": str(model.get("default", model.get("name", "")) or ""),
            "label": str(model.get("provider") or "Default")}
        return Engine(row["provider"], row["model"], row["label"], "")


def configured_engines():
    from hermes_cli.config import load_config_readonly
    # Validate the complete operator allowlist before resolving any added route.
    config = load_config_readonly()
    rows = _enrollments(config)
    default = _engine_target(config)
    label = config.get("radhouse_inference", {}).get("default_label")
    if label is not None:
        if not _identifier(label):
            raise ValueError("inference_enrollment_invalid")
        default = replace(default, label=label)
    engines = [default]
    for row in rows:
        if row["provider"] == default.provider:
            if row["model"] != default.model:
                raise ValueError("inference_default_enrollment_mismatch")
            engines[0] = replace(default, label=row["label"])
        else:
            engines.append(_engine_target(config, row))
    if len(engines) > 4 or len({engine.provider for engine in engines}) != len(engines):
        raise ValueError("inference_enrollment_invalid")
    return engines


def discover(engine):
    """One native-aware catalog GET, with Hermes's credential-safe HTTP opener."""
    from agent.command_token_source import materialize_probe_api_key
    from hermes_cli.models import _get_json, _custom_provider_ssl_context, _HERMES_USER_AGENT
    from hermes_cli.models_local import _lmstudio_server_root, _root_for_ollama_native_api

    base = engine.base_url.rstrip("/")
    if not base:
        raise ValueError("inference_engine_unavailable")
    headers = {"Accept": "application/json", "User-Agent": _HERMES_USER_AGENT}
    token = materialize_probe_api_key(engine.api_key)
    if token:
        headers["Authorization"] = "Bearer " + token
    headers.update(engine.headers)
    if engine.provider == "lmstudio":
        url, key = _lmstudio_server_root(base) + "/api/v1/models", "models"
    elif engine.provider in {"ollama", "custom:ollama"}:
        url, key = _root_for_ollama_native_api(base) + "/api/tags", "models"
    else:
        url, key = base + "/models", "data"
    ssl_context = _custom_provider_ssl_context(base)
    payload = _get_json(url, timeout=5.0, headers=headers,
        **({"ssl_context": ssl_context} if ssl_context is not None else {}))
    rows = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("inference_catalog_invalid")
    return rows


def _identifier(value):
    return type(value) is str and bool(value) and len(value) <= 512 and not any(ord(c) < 32 for c in value)


def _advertised_thinking(item):
    from hermes_cli.models_reasoning_caps import parse_openrouter_reasoning_capabilities

    parameters = item.get("supported_parameters")
    parsed = item
    if isinstance(parameters, list) and "reasoning_effort" in parameters:
        parsed = {**item, "supported_parameters": [*parameters, "reasoning"]}
    detail = parse_openrouter_reasoning_capabilities(parsed)
    raw_caps = item.get("capabilities")
    reasoning = raw_caps.get("reasoning") if isinstance(raw_caps, dict) else None
    allowed = reasoning.get("allowed_options") if isinstance(reasoning, dict) else None
    if isinstance(allowed, list) and all(type(option) is str for option in allowed):
        allowed = [option.strip().lower() for option in allowed]
    else:
        allowed = None
    if detail is None and allowed is not None:
        detail = {"supports_reasoning": any(option != "off" for option in allowed),
            "supported_efforts": allowed, "mandatory": "off" not in allowed}
    return detail, allowed


def _thinking(item, engine):
    from agent.reasoning_effort import OPENAI_COMPAT_WIRE_EFFORTS
    unknown = {"state": "unknown", "choices": [], "can_disable": False, "can_enable": False}
    detail, allowed = _advertised_thinking(item)
    if detail is None:
        return unknown
    if detail.get("supports_reasoning") is not True:
        return {**unknown, "state": "unsupported"}
    if engine.wire_kind not in {"custom", "lmstudio"}:
        return unknown
    if engine.wire_kind == "custom":
        parameters = item.get("supported_parameters")
        # The custom serializer sends top-level reasoning_effort, not the nested
        # reasoning field accepted by some aggregators. Both schema and value
        # evidence must describe the actual wire it can carry.
        if not isinstance(parameters, list) or "reasoning_effort" not in parameters:
            return unknown
    # Only actual engine-published choices, intersected with the native request decoder.
    efforts = detail.get("supported_efforts") or []
    choices = [effort for effort in OPENAI_COMPAT_WIRE_EFFORTS if effort != "none" and effort in efforts]
    if allowed is not None and engine.wire_kind == "lmstudio":
        from agent.lmstudio_reasoning import resolve_lmstudio_effort
        # LM Studio's advertised vocabulary may exceed the native serializer's
        # ceiling. Offer only levels it will actually send unchanged.
        choices = [effort for effort in choices
            if resolve_lmstudio_effort({"enabled": True, "effort": effort}, allowed) == effort]
    # A graded reasoning parameter is not evidence of a separate boolean On
    # operation. Hermes's custom serializer omits enabled=True without an effort.
    explicit_on = engine.wire_kind == "lmstudio" and allowed is not None and "on" in allowed
    off = ("off" in allowed if engine.wire_kind == "lmstudio" and allowed is not None else "none" in efforts)
    return {"state": "supported", "choices": choices, "can_disable": off and not detail.get("mandatory", False), "can_enable": explicit_on}


class NativeInferenceCatalog:
    def __init__(self, *, load_engine=configured_engine, fetch=discover, clock=time.time):
        self.load_engine, self.fetch, self.clock = load_engine, fetch, clock
        self.lock = Lock()
        self.cached = None
        self.until = 0
        self.engine = None

    def options(self, *, refresh=False):
        with self.lock:
            now = self.clock()
            if not refresh and self.cached is not None and now < self.until:
                return deepcopy(self.cached)
            checked = datetime.fromtimestamp(now, timezone.utc).isoformat()
            result = {"schema": SCHEMA, "state": "unavailable", "checked_at": checked,
                "engine": None, "current_model": None, "models": []}
            self.engine = None
            try:
                engine = self.load_engine()
                if not _identifier(engine.provider) or not _identifier(engine.model) or not _identifier(engine.label):
                    raise ValueError("inference_engine_invalid")
                self.engine = engine
                result.update(engine={"id": engine.provider, "label": engine.label}, current_model=engine.model)
                models, available = self._models(engine)
                result.update(models=models, state="available" if available else "unavailable")
            except Exception:
                # No stale model is made selectable after a failed refresh.
                if result["current_model"]:
                    result["models"] = [self._row(result["current_model"], available=False, reason="catalog_unavailable")]
            self.cached, self.until = result, now + CACHE_SECONDS
            return deepcopy(result)

    def _models(self, engine):
        if _openai_responses(engine):
            offered = {item.get("id") for item in self.fetch(engine) if isinstance(item, dict)
                and isinstance(item.get("id"), str)}
            return [{**self._row(model, available=model in offered,
                reason=None if model in offered else "not_offered", thinking=_openai_thinking(model)),
                "label": label} for model, label in OPENAI_MODELS.items()], True
        if engine.api_mode != "chat_completions":
            return [self._row(engine.model, available=False, reason="transport_unsupported")], False
        return self._chat_models(engine), True

    def _chat_models(self, engine):
        from hermes_cli.chat_catalog import catalog_item_is_generation
        rows, seen = [], set()
        for item in self.fetch(engine):
            if not isinstance(item, dict) or catalog_item_is_generation(item):
                continue
            model = item.get("id") or item.get("key") or item.get("name")
            if not _identifier(model) or model in seen or str(item.get("type") or "").lower() == "embedding":
                continue
            seen.add(model)
            rows.append(self._chat_model(engine, item, model))
        if engine.model not in seen:
            rows.append(self._row(engine.model, available=False, reason="not_offered"))
        return rows

    def _chat_model(self, engine, item, model):
        transport = item.get("api_mode")
        mode = engine.mode_reader(model) if engine.mode_reader is not None else engine.api_mode
        incompatible = mode != "chat_completions" or (transport is not None and transport != "chat_completions")
        return self._row(model, available=not incompatible,
            reason="transport_unsupported" if incompatible else None,
            thinking=_thinking(item, engine) if not incompatible else None)

    def _route_changed(self, admitted_engine, model):
        if admitted_engine.identity_reader is not None:
            return _identity_for_model(admitted_engine.config_identity, model) != _identity_for_model(
                admitted_engine.identity_reader(), model)
        current_engine = self.load_engine()
        return (admitted_engine.provider, admitted_engine.base_url.rstrip("/"), admitted_engine.api_mode,
            admitted_engine.headers) != (current_engine.provider, current_engine.base_url.rstrip("/"),
                current_engine.api_mode, current_engine.headers)

    @staticmethod
    def _row(model, *, available=True, reason=None, thinking=None):
        return {"id": model, "label": model, "available": available, "reason": reason,
            "thinking": thinking or {"state": "unknown", "choices": [], "can_disable": False, "can_enable": False}}

    def admission_error(self, body):
        if not any(key in body for key in ("provider", "model", "model_options")):
            return None
        catalog = self.options()
        with self.lock:
            # A concurrent explicit Refresh may have replaced both objects.
            catalog, admitted_engine = deepcopy(self.cached), self.engine
        if catalog["state"] != "available" or catalog["engine"] is None:
            return "inference_catalog_unavailable"
        try:
            if admitted_engine is None:
                return "inference_catalog_unavailable"
            changed = self._route_changed(admitted_engine, body.get("model"))
        except Exception:
            return "inference_catalog_unavailable"
        # Credential rotation does not change an engine. Endpoint/transport or
        # configured selector changes do; do not apply a cached previous catalog.
        if changed:
            return "inference_selection_changed"
        if body.get("provider") != catalog["engine"]["id"]:
            return "inference_selection_changed"
        row = next((row for row in catalog["models"] if row["id"] == body.get("model")), None)
        if row is None or not row["available"]:
            return "inference_model_unavailable"
        if "model_options" not in body:
            return None
        return self._reasoning_error(body["model_options"], row["thinking"])

    @staticmethod
    def _reasoning_error(options, caps):
        if type(options) is not dict or set(options) != {"reasoning"} or type(options["reasoning"]) is not dict:
            return "inference_selection_invalid"
        reasoning = options["reasoning"]
        if caps["state"] != "supported":
            return "inference_thinking_unavailable"
        if set(reasoning) == {"enabled"} and reasoning.get("enabled") is False and caps["can_disable"]:
            return None
        if set(reasoning) == {"enabled"} and reasoning.get("enabled") is True and caps["can_enable"]:
            return None
        if (set(reasoning) == {"enabled", "effort"} and reasoning.get("enabled") is True
                and reasoning.get("effort") in caps["choices"]):
            return None
        return "inference_thinking_unavailable"



class EnrolledInferenceCatalog:
    """Independent discovery, with one atomic provider-pair admission snapshot."""
    def __init__(self, *, load_engines=configured_engines, fetch=discover, clock=time.time):
        self.load_engines, self.fetch, self.clock = load_engines, fetch, clock
        self.lock = Lock()
        self.cached, self.children, self.until = None, {}, 0

    def _load_provider(self, provider):
        return next(engine for engine in self.load_engines() if engine.provider == provider)

    def options(self, *, refresh=False):
        with self.lock:
            now = self.clock()
            if not refresh and self.cached is not None and now < self.until:
                return deepcopy(self.cached)
            result = {"schema": SCHEMA, "state": "unavailable",
                "checked_at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
                "engine": None, "current_model": None, "engines": [], "models": []}
            children = {}
            try:
                engines = self.load_engines()
                if not 1 <= len(engines) <= 4 or len({e.provider for e in engines}) != len(engines):
                    raise ValueError("inference_enrollment_invalid")
                for engine in engines:
                    children[engine.provider] = NativeInferenceCatalog(
                        load_engine=lambda e=engine: e, fetch=self.fetch, clock=self.clock)
                with ThreadPoolExecutor(max_workers=len(children)) as pool:
                    futures = [pool.submit(copy_context().run, child.options, refresh=True)
                        for child in children.values()]
                    catalogs = [future.result() for future in futures]
                # Real engines check private configuration without resolving
                # credentials again. Injected engines can recheck their loader.
                for provider, child in children.items():
                    child.load_engine = lambda selected=provider: self._load_provider(selected)
                default = catalogs[0]
                result.update(engine=default["engine"], current_model=default["current_model"])
                for engine, catalog in zip(engines, catalogs):
                    result["engines"].append({"id": engine.provider, "label": engine.label,
                        "available": catalog["state"] == "available", "current_model": engine.model})
                    result["models"].extend({**row, "provider": engine.provider} for row in catalog["models"])
                if any(row["available"] for row in result["models"]):
                    result["state"] = "available"
            except Exception:
                children = {}
            self.cached, self.children, self.until = result, children, now + CACHE_SECONDS
            return deepcopy(result)

    def admission_error(self, body):
        if not any(key in body for key in ("provider", "model", "model_options")):
            return None
        self.options()
        with self.lock:
            child = self.children.get(body.get("provider"))
        if child is None:
            return "inference_selection_changed"
        return child.admission_error(body)


def _catalog(adapter):
    custom = getattr(adapter, "_radhouse_inference_catalog", None)
    if custom is not None:
        return custom
    try:
        from hermes_constants import get_hermes_home
        profile = str(get_hermes_home())
    except ImportError:
        profile = str(getattr(adapter, "hermes_home", None) or "sidecar-default")
    # Routed profiles on one adapter must never reuse another profile's engine metadata.
    catalogs = getattr(adapter, "_radhouse_inference_catalogs", None)
    if catalogs is None:
        catalogs = adapter._radhouse_inference_catalogs = {}
    if profile not in catalogs:
        fetcher = getattr(adapter, "fetch_hermes_model_options", None)
        if callable(fetcher):
            catalogs[profile] = HermesHttpInferenceCatalog(fetcher, config=Path(profile) / "config.yaml")
        else:
            catalogs[profile] = EnrolledInferenceCatalog()
    return catalogs[profile]


async def handle_inference(adapter, request):
    from aiohttp import web
    error = adapter._check_auth(request)
    if error is not None:
        return error
    refresh = request.query.get("refresh") == "true"
    result = await asyncio.to_thread(_catalog(adapter).options, refresh=refresh)
    error = adapter._check_auth(request)
    if error is not None:
        return error
    return web.json_response(result, headers={"Cache-Control": "no-store"})


async def inference_admission_error(adapter, body):
    """Call only for a genuinely new run, after durable replay lookup."""
    if body.get("radhouse_inference") is not True:
        return None
    override_fn = getattr(adapter, "_session_model_override_for", None)
    override = override_fn(body.get("session_id")) if callable(override_fn) else None
    if override and (override.get("model") != body.get("model") or override.get("provider") != body.get("provider")):
        return "inference_selection_changed"
    route_fn = getattr(adapter, "_resolve_route", None)
    route = route_fn(body.get("model")) if callable(route_fn) else None
    if route and any(key in route for key in ("base_url", "api_key", "command", "args", "api_mode", "extra_headers", "request_overrides")):
        return "inference_selection_changed"
    if route and (route.get("model", body.get("model")) != body.get("model")
            or route.get("provider", body.get("provider")) != body.get("provider")):
        return "inference_selection_changed"
    return await asyncio.to_thread(_catalog(adapter).admission_error, body)
