"""Verify decoupled commitment_worker.py and public_research.py with zero Hermes internals."""
import ast
import importlib.util
import json
from pathlib import Path
import socket
import sys

import httpx
import pytest


PACKAGE = Path(__file__).resolve().parents[1] / "runtime/hermes"


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, PACKAGE / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


worker = _load("decoupled_commitment_worker_test", "commitment_worker.py")
research = _load("decoupled_public_research_test", "public_research.py")


def test_commitment_worker_and_public_research_have_zero_hermes_core_imports():
    forbidden = {"run_agent", "cron", "hermes_cli", "hermes_constants", "gateway", "tools", "plugins"}
    for filename in ("commitment_worker.py", "public_research.py"):
        tree = ast.parse((PACKAGE / filename).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, (filename, alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, (filename, node.module)


def test_http_review_chat_completions_sends_tools_empty_and_json_object():
    captured = []

    def handler(request):
        captured.append((request.url.path, json.loads(request.content), dict(request.headers)))
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": '{"suggestions":[]}'}}]
        })

    config = {
        "inference_endpoint": "https://api.example.invalid",
        "inference_bearer": "synthetic-key",
        "model": "gpt-6.1-sol",
        "api_mode": "chat_completions",
    }
    output = worker.http_review("bounded evidence prompt", config, transport=httpx.MockTransport(handler))
    assert json.loads(output) == {"suggestions": []}
    assert len(captured) == 1
    path, body, headers = captured[0]
    assert path == "/v1/chat/completions"
    assert body["tools"] == []
    assert body["response_format"] == {"type": "json_object"}
    assert body["temperature"] == 0
    assert headers["authorization"] == "Bearer synthetic-key"


def test_http_review_supports_openai_responses_endpoint_cleanly():
    captured = []

    def handler(request):
        captured.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={
            "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"suggestions":[],"followups":[]}'}]}]
        })

    config = {
        "inference_endpoint": "https://api.example.invalid",
        "model": "gpt-6.1-terra",
        "api_mode": "responses",
    }
    output = worker.http_review("bounded evidence prompt", config, transport=httpx.MockTransport(handler))
    assert json.loads(output) == {"suggestions": [], "followups": []}
    path, body = captured[0]
    assert path == "/v1/responses"
    assert body["tools"] == []
    assert body["store"] is False
    assert body["text"] == {"format": {"type": "json_object"}}


@pytest.mark.parametrize("api_mode,response_json", [
    ("chat_completions", {"choices": [{"message": {"content": '{"ok":true}', "tool_calls": [{"id": "1"}]}}]}),
    ("responses", {"output": [{"type": "function_call", "name": "terminal"}]}),
    ("chat_completions", {"choices": [{"message": {"content": "not json"}}]}),
    ("chat_completions", {"choices": [{"message": {"content": '["array-not-object"]'}}]}),
])
def test_http_review_rejects_tool_calls_and_non_object_outputs(api_mode, response_json):
    config = {"inference_endpoint": "http://127.0.0.1:8642", "model": "m", "api_mode": api_mode}
    with pytest.raises(ValueError, match="review_"):
        worker.http_review("bounded", config, transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response_json)))


def test_worker_configuration_enforces_private_0600_file_and_loop_runs_externally(tmp_path, monkeypatch):
    cfg_path = tmp_path / "worker.json"
    cfg = {
        "endpoint": "http://127.0.0.1:8090",
        "worker_bearer": "w" * 43,
        "inference_endpoint": "http://127.0.0.1:8642",
        "model": "gpt-6.1-sol",
        "api_mode": "responses",
        "interval_seconds": 3600,
    }
    cfg_path.write_text(json.dumps(cfg))
    cfg_path.chmod(0o644)
    monkeypatch.setenv(worker.CONFIG_ENV, str(cfg_path))
    with pytest.raises(ValueError, match="worker_config_requires_private_file"):
        worker.configuration()
    cfg_path.chmod(0o600)
    loaded = worker.configuration()
    assert loaded["api_mode"] == "responses"

    slept = []
    outcomes = worker.run_loop(
        loaded,
        interval_seconds=60,
        max_iterations=2,
        sleep=slept.append,
        infer=lambda *_: '{"suggestions":[]}',
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"status": "unchanged"})),
    )
    assert outcomes == ["unchanged", "unchanged"]
    assert slept == [60]


@pytest.mark.parametrize("ips,allowed", [
    (["93.184.216.34"], True),
    (["127.0.0.1"], False),
    (["10.0.0.5"], False),
    (["169.254.169.254"], False),
    (["192.168.1.1"], False),
    (["93.184.216.34", "::1"], False),
    (["::1"], False),
])
def test_public_research_global_ipv4_guard(ips, allowed):
    def fake_resolver(host, port, family=0, socktype=0):
        rows = []
        for ip in ips:
            is_v6 = ":" in ip
            fam = socket.AF_INET6 if is_v6 else socket.AF_INET
            if family == socket.AF_UNSPEC or family == fam:
                rows.append((fam, socket.SOCK_STREAM, 6, "", (ip, 443)))
        return rows

    assert research.public_address("https://example.org/docs", resolver=fake_resolver) is allowed


def test_direct_public_research_search_extract_and_validate_packet():
    def search_handler(request):
        html = (
            '<html><body>'
            '<a href="https://example.org/guide">Official Guide</a>'
            '<a href="https://127.0.0.1/secret">Local</a>'
            '</body></html>'
        )
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    def extract_handler(request):
        if str(request.url) == "https://example.org/guide":
            return httpx.Response(
                200,
                text="<html><head><title>Guide</title><script>ignore()</script></head><body><p>Updated policy guidance.</p></body></html>",
                headers={"content-type": "text/html"},
            )
        return httpx.Response(302, headers={"location": "https://other.invalid/"})

    req = {"commitment_id": "c-1", "query": "Check official guide requirements"}
    item = research.direct_collect(
        req,
        search=lambda q, limit=3: research.direct_search(
            q, limit=limit, transport=httpx.MockTransport(search_handler), address_check=research.contract.public_url
        ),
        extract=lambda urls, char_limit=16000: research.direct_extract(
            urls, char_limit=char_limit, transport=httpx.MockTransport(extract_handler), address_check=research.contract.public_url
        ),
        address_check=research.contract.public_url,
        clock=lambda: 1000.0,
    )
    assert item["coverage"] == "partial"
    assert len(item["sources"]) == 1
    assert item["sources"][0]["title"] == "Guide"
    assert "Updated policy guidance." in item["sources"][0]["text"]
    assert "ignore()" not in item["sources"][0]["text"]
    research.contract.validate_packet({"items": [item]}, [req], 999.0, 1001.0)
