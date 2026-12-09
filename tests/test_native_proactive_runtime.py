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


def test_p1_6_commitment_worker_dedups_v1_bounds_reads_honors_ca_and_rejects_responses_calls(tmp_path, monkeypatch):
    """P1-6: No /v1/v1 doubling, ca_file SSL honored, bounded streaming read, *_call and status!=completed rejected."""
    seen_paths = []

    def ok_handler(request):
        seen_paths.append(request.url.path)
        if request.url.path.endswith("/responses"):
            return httpx.Response(200, json={
                "status": "completed",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"ok":true}'}]}],
            })
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok":true}'}}]})

    for mode, expected_path in (("chat_completions", "/v1/chat/completions"), ("responses", "/v1/responses")):
        cfg = {"inference_endpoint": "https://api.example.invalid/v1", "model": "m", "api_mode": mode}
        out = worker.http_review("prompt", cfg, transport=httpx.MockTransport(ok_handler))
        assert json.loads(out) == {"ok": True}
        assert seen_paths[-1] == expected_path

    # Rejects *_call types (web_search_call, mcp_call, code_interpreter_call) and status != "completed".
    for bad_payload in (
        {"status": "completed", "output": [{"type": "web_search_call", "id": "ws_1"}]},
        {"status": "completed", "output": [{"type": "mcp_call", "name": "x"}]},
        {"status": "completed", "output": [{"type": "code_interpreter_call"}]},
        {"status": "incomplete", "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"ok":true}'}]}]},
        {"status": "failed", "output_text": '{"ok":true}'},
    ):
        cfg = {"inference_endpoint": "https://api.example.invalid/v1", "model": "m", "api_mode": "responses"}
        with pytest.raises(ValueError, match="review_"):
            worker.http_review("prompt", cfg, transport=httpx.MockTransport(lambda _, p=bad_payload: httpx.Response(200, json=p)))

    # Bounded streaming read aborts oversized body immediately without loading full payload.
    class OversizedStream(httpx.SyncByteStream):
        def __init__(self):
            self.chunks_yielded = 0

        def __iter__(self):
            for _ in range(100):
                self.chunks_yielded += 1
                yield b"x" * 16384

    stream_obj = OversizedStream()
    cfg = {"inference_endpoint": "https://api.example.invalid/v1", "model": "m", "api_mode": "chat_completions"}
    with pytest.raises(ValueError, match="review_response_too_large"):
        worker.http_review("prompt", cfg, transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=stream_obj)))
    assert stream_obj.chunks_yielded < 25  # stopped as soon as MAX_HTTP_RESPONSE_BYTES was exceeded!

    # ca_file SSL context is wired into httpx.Client when transport is None.
    ca_calls = []
    sentinel_ctx = object()
    monkeypatch.setattr(worker.ssl, "create_default_context", lambda cafile=None: (ca_calls.append(cafile), sentinel_ctx)[1])
    captured_verify = []

    class FakeClient:
        def __init__(self, **kwargs):
            captured_verify.append(kwargs.get("verify"))

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            pass

        def stream(self, *_a, **_kw):
            class _Resp:
                status_code = 200
                def __enter__(self): return self
                def __exit__(self, *_a): pass
                def iter_bytes(self): yield b'{"choices":[{"message":{"content":"{\\"ok\\":true}"}}]}'
            return _Resp()

    monkeypatch.setattr(worker.httpx, "Client", FakeClient)
    worker.http_review("prompt", {"inference_endpoint": "https://api.example.invalid/v1", "model": "m", "ca_file": "/fake/ca.pem"})
    assert ca_calls == ["/fake/ca.pem"]
    assert captured_verify == [sentinel_ctx]


def test_p1_7_public_research_dns_rebinding_pinning_ddg_unwrap_and_bounded_search():
    """P1-7: Single-resolve IP pinning with preserved SNI/Host, DDG https://duckduckgo.com/l/?uddg= unwrap, bounded direct_search."""
    # 1. DNS-rebinding attack: 1st call returns global IP, 2nd call would return 127.0.0.1!
    resolve_calls = []

    def rebinding_resolver(host, port, family=0, socktype=0):
        resolve_calls.append(host)
        if len(resolve_calls) == 1:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    captured_requests = []

    def pinned_handler(request):
        captured_requests.append((str(request.url), request.headers.get("host"), request.extensions.get("sni_hostname")))
        return httpx.Response(200, text="<html><title>Pinned</title><body>Safe body</body></html>", headers={"content-type": "text/html"})

    raw = research.direct_extract(
        ["https://example.org/docs"],
        transport=httpx.MockTransport(pinned_handler),
        resolver=rebinding_resolver,
    )
    parsed = json.loads(raw)
    assert len(resolve_calls) == 1  # Resolved ONCE — zero TOCTOU second lookup!
    assert captured_requests == [("https://93.184.216.34/docs", "example.org", "example.org")]
    assert parsed["results"][0]["title"] == "Pinned"

    # Rejects multicast, link-local, unspecified, reserved, and IPv4-mapped loopback IPv6.
    for bad_ip in ("224.0.0.1", "169.254.169.254", "0.0.0.0", "240.0.0.1", "::ffff:127.0.0.1"):
        def bad_resolver(host, port, family=0, socktype=0, _ip=bad_ip):
            fam = socket.AF_INET6 if ":" in _ip else socket.AF_INET
            return [(fam, socket.SOCK_STREAM, 6, "", (_ip, port))]
        assert research.public_address("https://example.org/page", resolver=bad_resolver) is False

    # 2. DuckDuckGo https://duckduckgo.com/l/?uddg=... redirect unwrapped BEFORE startswith("https://")!
    assert (
        research._extract_ddg_target(
            "https://duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.example.org%2Fguide%3Futm_source%3Dddg&rut=123"
        )
        == "https://docs.example.org/guide"
    )
    assert research._extract_ddg_target("https://duckduckgo.com/l/?uddg=http%3A%2F%2F127.0.0.1%2Fsecret") is None
    assert research._extract_ddg_target("https://duckduckgo.com/about") is None

    # 3. direct_search bounds streaming reads to MAX_PAGE_BYTES!
    class HugeSearchStream(httpx.SyncByteStream):
        def __init__(self):
            self.chunks = 0

        def __iter__(self):
            yield b'<html><body><a href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fok">OK</a>'
            for _ in range(100):
                self.chunks += 1
                yield b" " * 16384

    huge = HugeSearchStream()
    res = json.loads(
        research.direct_search(
            "official docs",
            transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=huge, headers={"content-type": "text/html"})),
            address_check=research.contract.public_url,
        )
    )
    assert res["success"] is True
    assert res["data"]["web"][0]["url"] == "https://example.org/ok"
    assert huge.chunks < 25  # bounded read stopped early!
