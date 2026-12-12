"""Model choices belong to the configured engine, and to one submitted turn."""
from copy import deepcopy
from datetime import datetime

from .types import Rejected

SCHEMA = "radhouse.inference.v1"
REASONS = {None, "transport_unsupported", "not_offered", "catalog_unavailable"}


def _text(value, *, optional=False):
    if optional and value is None:
        return None
    if type(value) is not str or not value or len(value) > 512 or any(ord(c) < 32 for c in value):
        raise ValueError("inference_response_invalid")
    return value



def _normalize_engine(value):
    if value is None:
        return None
    if type(value) is not dict:
        raise ValueError("inference_response_invalid")
    return {"id": _text(value.get("id")), "label": _text(value.get("label"))}


def _normalize_engines(rows, default):
    if type(rows) is not list or not 1 <= len(rows) <= 12:
        raise ValueError("inference_response_invalid")
    result, seen = [], set()
    for row in rows:
        if type(row) is not dict or type(row.get("available")) is not bool:
            raise ValueError("inference_response_invalid")
        item = {key: _text(row.get(key)) for key in ("id", "label", "current_model")}
        item["available"] = row["available"]
        if item["id"] in seen:
            raise ValueError("inference_response_invalid")
        seen.add(item["id"])
        result.append(item)
    if default is None or default["id"] not in seen:
        raise ValueError("inference_response_invalid")
    return result


def _normalize_thinking(value):
    if type(value) is not dict or value.get("state") not in {"supported", "unsupported", "unknown"}:
        raise ValueError("inference_response_invalid")
    choices = value.get("choices")
    if type(choices) is not list or any(
        type(choice) is not str or not choice.isascii() or not choice.isalpha() or len(choice) > 20
        for choice in choices
    ) or len(set(choices)) != len(choices):
        raise ValueError("inference_response_invalid")
    if type(value.get("can_disable")) is not bool or type(value.get("can_enable")) is not bool:
        raise ValueError("inference_response_invalid")
    if value["state"] != "supported" and (choices or value["can_disable"] or value["can_enable"]):
        raise ValueError("inference_response_invalid")
    return {"state": value["state"], "choices": list(choices),
        "can_disable": value["can_disable"], "can_enable": value["can_enable"]}



def _check_model_availability(row, state, engine, enrolled):
    if not row["available"]:
        if row.get("reason") is None:
            raise ValueError("inference_response_invalid")
        return
    if row.get("reason") is not None or engine is None or state != "available":
        raise ValueError("inference_response_invalid")
    if enrolled and not engine["available"]:
        raise ValueError("inference_response_invalid")


def _normalize_model(row, state, default, engines):
    if type(row) is not dict or type(row.get("available")) is not bool or row.get("reason") not in REASONS:
        raise ValueError("inference_response_invalid")
    provider = _text(row.get("provider")) if engines is not None else None
    engine = next((item for item in engines if item["id"] == provider), None) if engines is not None else default
    if engines is not None and engine is None:
        raise ValueError("inference_response_invalid")
    _check_model_availability(row, state, engine, engines is not None)
    return {**({"provider": provider} if engines is not None else {}),
        "id": _text(row.get("id")), "label": _text(row.get("label")),
        "available": row["available"], "reason": row.get("reason"),
        "thinking": _normalize_thinking(row.get("thinking"))}


def normalize_catalog(value):
    """Allowlist the public shape; provider URLs, headers and credentials stay native."""
    if type(value) is not dict or value.get("schema") != SCHEMA or value.get("state") not in {"available", "unavailable"}:
        raise ValueError("inference_response_invalid")
    checked = value.get("checked_at")
    if checked is not None:
        _text(checked)
        if datetime.fromisoformat(checked.replace("Z", "+00:00")).tzinfo is None:
            raise ValueError("inference_response_invalid")
    engine = _normalize_engine(value.get("engine"))
    engines = _normalize_engines(value["engines"], engine) if value.get("engines") is not None else None
    models = value.get("models")
    if type(models) is not list:
        raise ValueError("inference_response_invalid")
    result, seen = [], set()
    for row in models:
        model = _normalize_model(row, value["state"], engine, engines)
        identity = (model.get("provider"), model["id"])
        if identity in seen:
            raise ValueError("inference_response_invalid")
        seen.add(identity)
        result.append(model)
    return {"schema": SCHEMA, "state": value["state"], "checked_at": checked, "engine": engine,
        "current_model": _text(value.get("current_model"), optional=True), "models": result,
        **({"engines": engines} if engines is not None else {})}


def validate_selection(selection, catalog):
    """Return only the immutable native kwargs a new turn may dispatch."""
    if selection is None:
        return {}
    if type(selection) is not dict or set(selection) not in ({"model", "thinking"}, {"provider", "model", "thinking"}):
        raise Rejected("inference_selection_invalid", 422)
    model, thinking = selection["model"], selection["thinking"]
    provider = selection.get("provider")
    if "provider" in selection:
        try:
            _text(provider)
        except ValueError:
            raise Rejected("inference_selection_invalid", 422) from None
        if model is None:
            raise Rejected("inference_selection_invalid", 422)
    if model is not None:
        try:
            _text(model)
        except ValueError:
            raise Rejected("inference_selection_invalid", 422) from None
    if type(thinking) is not str:
        raise Rejected("inference_selection_invalid", 422)
    if model is None and thinking == "default":
        return {}
    if catalog["state"] != "available" or catalog["engine"] is None:
        raise Rejected("inference_catalog_unavailable", 503)
    selected = model or catalog["current_model"]
    provider = provider or catalog["engine"]["id"]
    row = next((row for row in catalog["models"] if row["id"] == selected
        and row.get("provider", catalog["engine"]["id"]) == provider), None)
    if row is None or not row["available"]:
        raise Rejected("inference_model_unavailable", 409)
    result = {"provider": provider, "model": row["id"]}
    caps = row["thinking"]
    if thinking == "default":
        return result
    if caps["state"] != "supported":
        raise Rejected("inference_thinking_unavailable", 409)
    if thinking == "off" and caps["can_disable"]:
        result["model_options"] = {"reasoning": {"enabled": False}}
    elif thinking == "on" and caps["can_enable"]:
        result["model_options"] = {"reasoning": {"enabled": True}}
    elif thinking in caps["choices"]:
        result["model_options"] = {"reasoning": {"enabled": True, "effort": thinking}}
    else:
        raise Rejected("inference_thinking_unavailable", 409)
    return result


def _normalize_hermes_reasoning_caps(caps):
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
        choices = list(dict.fromkeys(
            str(item).strip().lower()
            for item in raw_efforts
            if isinstance(item, str) and str(item).strip().lower() in allowed_efforts
        ))
        lowered = {item.strip().lower() for item in raw_efforts if isinstance(item, str)}
        can_disable = bool(reasoning.get("can_disable", reasoning.get("can_disable_reasoning", bool(lowered & {"none", "off"}))))
        can_enable = bool(reasoning.get("can_enable", False))
        return {"state": "supported", "choices": choices, "can_disable": can_disable, "can_enable": can_enable}
    return {"state": "unknown", "choices": [], "can_disable": False, "can_enable": False}


def normalize_hermes_model_options(payload, *, checked_at=None):
    """Normalize stock Hermes v1.0.0 GET /api/model/options into radhouse.inference.v1."""
    if type(payload) is not dict or type(payload.get("providers")) is not list:
        raise ValueError("inference_response_invalid")
    current_provider = payload.get("provider") if type(payload.get("provider")) is str and payload.get("provider") else None
    current_model = payload.get("model") if type(payload.get("model")) is str and payload.get("model") else None
    ordered_providers = sorted(
        (row for row in payload["providers"] if type(row) is dict),
        key=lambda row: 0 if str(row.get("slug") or row.get("provider") or row.get("id") or "").strip() == current_provider else 1,
    )
    engines, models, seen_engines, seen_models = [], [], set(), set()
    for row in ordered_providers:
        slug = str(row.get("slug") or row.get("provider") or row.get("id") or "").strip()
        if not slug or slug in seen_engines:
            continue
        authenticated = row.get("authenticated")
        configured = row.get("configured")
        if (authenticated is False or (authenticated is None and configured is False)) and slug != current_provider:
            continue
        label = str(row.get("label") or row.get("display_name") or row.get("name") or slug).strip() or slug
        raw_models = row.get("models") if isinstance(row.get("models"), list) else []
        caps_map = row.get("capabilities") if isinstance(row.get("capabilities"), dict) else {}
        row_default = str(row.get("default_model") or row.get("current_model") or (current_model if slug == current_provider else "") or "").strip()
        provider_models = []
        for entry in raw_models:
            model_id = entry.get("id") if isinstance(entry, dict) else entry
            if type(model_id) is not str or not model_id or (slug, model_id) in seen_models:
                continue
            seen_models.add((slug, model_id))
            model_label = entry.get("label") if isinstance(entry, dict) and type(entry.get("label")) is str and entry.get("label") else model_id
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
                "thinking": _normalize_hermes_reasoning_caps(model_caps),
            })
        if not row_default and provider_models:
            row_default = provider_models[0]["id"]
        if not row_default:
            continue
        seen_engines.add(slug)
        available = bool(provider_models)
        engines.append({"id": slug, "label": label, "available": available, "current_model": row_default})
        if not provider_models:
            models.append({
                "provider": slug,
                "id": row_default,
                "label": row_default,
                "available": False,
                "reason": "not_offered",
                "thinking": {"state": "unknown", "choices": [], "can_disable": False, "can_enable": False},
            })
        else:
            models.extend(provider_models)
        if len(engines) >= 4:
            break
    if not engines:
        return {"schema": SCHEMA, "state": "unavailable", "checked_at": checked_at,
                "engine": None, "current_model": None, "models": []}
    primary = next((item for item in engines if item["id"] == current_provider), engines[0])
    default_model = current_model or primary["current_model"]
    state = "available" if any(row["available"] for row in models) else "unavailable"
    return normalize_catalog({
        "schema": SCHEMA,
        "state": state,
        "checked_at": checked_at,
        "engine": {"id": primary["id"], "label": primary["label"]},
        "current_model": default_model,
        "engines": engines,
        "models": models,
    })


class InferenceService:
    def __init__(self, hermes):
        self.hermes = hermes

    def options(self, *, refresh=False):
        try:
            path = "v1/inference/options" + ("?refresh=true" if refresh else "")
            requester = getattr(self.hermes, "sidecar_request", None) or self.hermes._request
            payload, _ = requester("GET", path, expected_status=200)
            return normalize_catalog(payload)
        except Exception:
            model_options_fn = getattr(self.hermes, "model_options", None)
            if callable(model_options_fn):
                try:
                    raw = model_options_fn(refresh=refresh)
                    return normalize_hermes_model_options(raw)
                except Exception:
                    pass
            return {"schema": SCHEMA, "state": "unavailable", "checked_at": None,
                "engine": None, "current_model": None, "models": []}

    def resolve(self, selection):
        # Default chat remains usable even when model discovery is down.
        if selection is None or selection == {"model": None, "thinking": "default"}:
            return {}
        return deepcopy(validate_selection(selection, self.options()))
