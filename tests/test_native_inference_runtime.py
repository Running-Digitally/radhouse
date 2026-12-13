"""Verify stock Hermes v1.0.0 /api/model/options normalization and admission."""
import asyncio
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / "runtime/hermes"


def module_from_file(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


native = module_from_file("native_inference_runtime_test", PACKAGE / "native_inference.py")


def sample_real_hermes_v1_0_0_options():
    """Verbatim stock upstream Hermes v1.0.0 GET /api/model/options payload shape."""
    return {
        "provider": "openai",
        "model": "gpt-6.1-sol",
        "providers": [
            {
                "slug": "anthropic",
                "label": "Anthropic",
                "authenticated": False,
                "default_model": "claude-sonnet-4-6",
                "models": ["claude-sonnet-4-6"],
                "capabilities": {
                    "claude-sonnet-4-6": {
                        "fast": False,
                        "reasoning": True,
                        "reasoning_efforts": ["low", "medium", "high"],
                        "can_disable_reasoning": True,
                    }
                },
            },
            {
                "slug": "openai",
                "label": "OpenAI",
                "authenticated": True,
                "default_model": "gpt-6.1-sol",
                "models": ["gpt-6.1-sol", "gpt-6.1-terra", "gpt-6-mini"],
                "capabilities": {
                    "gpt-6.1-sol": {
                        "fast": False,
                        "reasoning": True,
                        "reasoning_efforts": ["low", "medium", "high"],
                        "can_disable_reasoning": False,
                    },
                    "gpt-6.1-terra": {
                        "fast": False,
                        "reasoning": True,
                        "reasoning_efforts": ["low", "high", "none"],
                        "can_disable_reasoning": True,
                    },
                    "gpt-6-mini": {
                        "fast": True,
                        "reasoning": False,
                        "reasoning_efforts": [],
                        "can_disable_reasoning": False,
                    },
                },
            },
            {
                "slug": "openrouter",
                "label": "OpenRouter",
                "authenticated": True,
                "default_model": "qwen/qwen3-coder",
                "models": ["qwen/qwen3-coder"],
                "capabilities": {},
            },
        ],
    }


def sample_hermes_v1_options():
    return {
        "provider": "openai",
        "model": "gpt-6.1-sol",
        "providers": [
            {
                "slug": "openai",
                "label": "OpenAI",
                "configured": True,
                "default_model": "gpt-6.1-sol",
                "models": ["gpt-6.1-sol", "gpt-6.1-terra"],
                "capabilities": {
                    "gpt-6.1-sol": {"reasoning": {"supported": True, "efforts": ["low", "medium", "high"], "can_disable": False}},
                    "gpt-6.1-terra": {"reasoning": {"supported": True, "efforts": ["low", "high", "none"], "can_disable": True}},
                },
            },
            {
                "slug": "unconfigured-vendor",
                "label": "Unconfigured",
                "configured": False,
                "models": ["ignored-model"],
            },
            {
                "slug": "lmstudio",
                "label": "LM Studio",
                "configured": True,
                "default_model": "local-qwen",
                "models": ["local-qwen"],
            },
        ],
    }


def test_p0_6_normalize_real_upstream_hermes_v1_0_0_flat_capabilities_and_authenticated_flag():
    normalized = native.normalize_hermes_model_options(sample_real_hermes_v1_0_0_options(), now=1700000000)
    assert normalized["schema"] == native.SCHEMA
    assert normalized["state"] == "available"
    assert normalized["engine"] == {"id": "openai", "label": "OpenAI"}
    assert normalized["current_model"] == "gpt-6.1-sol"
    # Unauthenticated provider filtered out; current_provider placed first.
    assert [e["id"] for e in normalized["engines"]] == ["openai", "openrouter"]
    by_pair = {(m["provider"], m["id"]): m for m in normalized["models"]}
    assert ("anthropic", "claude-sonnet-4-6") not in by_pair
    assert by_pair[("openai", "gpt-6.1-sol")]["thinking"] == {
        "state": "supported", "choices": ["low", "medium", "high"], "can_disable": False, "can_enable": False
    }
    assert by_pair[("openai", "gpt-6.1-terra")]["thinking"] == {
        "state": "supported", "choices": ["low", "high"], "can_disable": True, "can_enable": False
    }
    assert by_pair[("openai", "gpt-6-mini")]["thinking"] == {
        "state": "unsupported", "choices": [], "can_disable": False, "can_enable": False
    }
    assert by_pair[("openrouter", "qwen/qwen3-coder")]["thinking"]["state"] == "unknown"

    # Admission checks against real Hermes v1.0.0 normalized catalog:
    catalog = native.HermesHttpInferenceCatalog(lambda refresh=False: sample_real_hermes_v1_0_0_options())
    assert catalog.admission_error({"provider": "openai", "model": "gpt-6.1-sol", "model_options": {"reasoning": {"enabled": True, "effort": "medium"}}}) is None
    assert catalog.admission_error({"provider": "openai", "model": "gpt-6.1-sol", "model_options": {"reasoning": {"enabled": False}}}) == "inference_thinking_unavailable"
    assert catalog.admission_error({"provider": "openai", "model": "gpt-6.1-terra", "model_options": {"reasoning": {"enabled": False}}}) is None
    assert catalog.admission_error({"provider": "openai", "model": "gpt-6-mini", "model_options": {"reasoning": {"enabled": True, "effort": "low"}}}) == "inference_thinking_unavailable"


def test_current_provider_preserved_above_authenticated_picker_limit():
    payload = {
        "provider": "provider-15",
        "model": "m15",
        "providers": [
            {"slug": f"provider-{i}", "label": f"Provider {i}", "authenticated": True, "models": [f"m{i}"]}
            for i in range(1, 17)
        ],
    }
    normalized = native.normalize_hermes_model_options(payload, now=1700000000)
    assert len(normalized["engines"]) == 12
    assert normalized["engine"]["id"] == "provider-15"
    assert any(e["id"] == "provider-15" for e in normalized["engines"])


def test_normalize_hermes_v1_model_options_filters_unconfigured_and_preserves_reasoning():
    normalized = native.normalize_hermes_model_options(sample_hermes_v1_options(), now=1700000000)
    assert normalized["schema"] == native.SCHEMA
    assert normalized["state"] == "available"
    assert normalized["engine"] == {"id": "openai", "label": "OpenAI"}
    assert normalized["current_model"] == "gpt-6.1-sol"
    assert [e["id"] for e in normalized["engines"]] == ["openai", "lmstudio"]
    by_pair = {(m["provider"], m["id"]): m for m in normalized["models"]}
    assert ("unconfigured-vendor", "ignored-model") not in by_pair
    assert by_pair[("openai", "gpt-6.1-sol")]["thinking"] == {
        "state": "supported", "choices": ["low", "medium", "high"], "can_disable": False, "can_enable": False
    }
    assert by_pair[("openai", "gpt-6.1-terra")]["thinking"] == {
        "state": "supported", "choices": ["low", "high"], "can_disable": True, "can_enable": False
    }
    assert by_pair[("lmstudio", "local-qwen")]["thinking"]["state"] == "unknown"


def test_hermes_http_inference_catalog_caches_refreshes_and_admits():
    calls = []
    now = [1000.0]

    def fetch(*, refresh=False):
        calls.append(refresh)
        return sample_hermes_v1_options()

    catalog = native.HermesHttpInferenceCatalog(fetch, clock=lambda: now[0])
    first = catalog.options()
    second = catalog.options()
    assert first == second and calls == [False]
    catalog.options(refresh=True)
    assert calls == [False, True]

    assert catalog.admission_error({"provider": "openai", "model": "gpt-6.1-sol", "model_options": {"reasoning": {"enabled": True, "effort": "high"}}}) is None
    assert catalog.admission_error({"provider": "openai", "model": "gpt-6.1-sol", "model_options": {"reasoning": {"enabled": False}}}) == "inference_thinking_unavailable"
    assert catalog.admission_error({"provider": "openai", "model": "gpt-6.1-terra", "model_options": {"reasoning": {"enabled": False}}}) is None
    assert catalog.admission_error({"provider": "openai", "model": "missing-model"}) == "inference_model_unavailable"
    assert catalog.admission_error({"provider": "other", "model": "gpt-6.1-sol"}) == "inference_selection_changed"


def test_sidecar_inference_admission_uses_hermes_http_catalog_without_hermes_cli():
    adapter = SimpleNamespace(
        hermes_home="/synthetic",
        fetch_hermes_model_options=lambda refresh=False: sample_hermes_v1_options(),
    )
    ok = asyncio.run(native.inference_admission_error(adapter, {
        "radhouse_inference": True, "session_id": "s1", "provider": "openai", "model": "gpt-6.1-sol",
    }))
    assert ok is None
    denied = asyncio.run(native.inference_admission_error(adapter, {
        "radhouse_inference": True, "session_id": "s1", "provider": "openai", "model": "nonexistent",
    }))
    assert denied == "inference_model_unavailable"


def test_cached_model_list_updates_on_provider_save(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("first")
    calls = []

    def fetch(*, refresh):
        calls.append(refresh)
        slug = "rh-local-1234567890abcdef"
        model = config.read_text()
        return {"provider": slug, "model": model, "providers": [
            {"slug": slug, "models": [model], "default_model": model, "configured": True}]}

    catalog = native.HermesHttpInferenceCatalog(fetch, config=config, clock=lambda: 1234)
    assert catalog.options()["engine"]["label"] == "Local CDEF"
    assert catalog.options()["current_model"] == "first"
    replacement = tmp_path / "updated"
    replacement.write_text("second")
    replacement.replace(config)
    assert catalog.options()["current_model"] == "second"
    assert calls == [False, True]
