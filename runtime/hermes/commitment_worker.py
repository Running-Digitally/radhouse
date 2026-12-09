"""Standalone external worker for the bounded Radhouse commitment-review lane.

Decoupled from Hermes internals: uses tool-free HTTP POST /v1/chat/completions
(or POST /v1/responses) with explicit tools=[] and JSON object output, plus an
external hourly loop or one-shot invocation (no AIAgent or cron.jobs imports).
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import sys
import time
from urllib.parse import urlsplit

import httpx


CONFIG_ENV = "RADHOUSE_COMMITMENT_WORKER_CONFIG"
JOB_NAME = "radhouse-commitment-review-v1"
MAX_PROMPT_BYTES = 60_000
MAX_OUTPUT_BYTES = 12_000
MAX_HTTP_RESPONSE_BYTES = 262_144
DEFAULT_INTERVAL_SECONDS = 3600
VALID_API_MODES = frozenset({"chat_completions", "responses"})


def research_module():
    spec = importlib.util.spec_from_file_location(
        "radhouse_public_research", Path(__file__).with_name("public_research.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _is_loopback_host(hostname: str | None) -> bool:
    if not hostname:
        return False
    if hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _validate_url(raw: object, *, require_loopback: bool = False) -> str:
    if type(raw) is not str or not raw:
        raise ValueError("invalid_worker_config")
    parsed = urlsplit(raw)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("invalid_worker_config")
    if parsed.scheme == "http" and not _is_loopback_host(parsed.hostname):
        raise ValueError("invalid_worker_config")
    if require_loopback and not _is_loopback_host(parsed.hostname):
        raise ValueError("invalid_worker_config")
    return raw.rstrip("/")


def configuration():
    path = Path(os.environ[CONFIG_ENV])
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid not in {0, os.getuid()} or info.st_mode & 0o077:
        raise ValueError("worker_config_requires_private_file")
    value = json.loads(path.read_text(encoding="utf-8"))
    if type(value) is not dict:
        raise ValueError("invalid_worker_config")
    required = {"endpoint", "worker_bearer", "model", "inference_endpoint"}
    optional = {"provider", "inference_bearer", "api_mode", "ca_file", "tls_server_name", "interval_seconds"}
    if not required <= set(value) or set(value) - required - optional:
        raise ValueError("invalid_worker_config")

    _validate_url(value["endpoint"], require_loopback=True)
    _validate_url(value["inference_endpoint"], require_loopback=False)

    if (
        type(value["worker_bearer"]) is not str
        or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", value["worker_bearer"])
        or type(value["model"]) is not str
        or not value["model"].strip()
        or len(value["model"]) > 512
    ):
        raise ValueError("invalid_worker_config")

    if "provider" in value and (
        type(value["provider"]) is not str or not value["provider"].strip() or len(value["provider"]) > 512
    ):
        raise ValueError("invalid_worker_config")

    if "inference_bearer" in value and value["inference_bearer"] is not None:
        token = value["inference_bearer"]
        if type(token) is not str or len(token) > 4096 or any(ord(c) <= 0x20 or ord(c) > 0x7E for c in token):
            raise ValueError("invalid_worker_config")

    api_mode = value.get("api_mode", "chat_completions")
    if type(api_mode) is not str or api_mode not in VALID_API_MODES:
        raise ValueError("invalid_worker_config")

    if "interval_seconds" in value:
        interval = value["interval_seconds"]
        if type(interval) is not int or not 60 <= interval <= 86400:
            raise ValueError("invalid_worker_config")

    endpoint = urlsplit(value["endpoint"])
    if endpoint.scheme == "https":
        ca_file = value.get("ca_file")
        tls_name = value.get("tls_server_name")
        if (
            type(ca_file) is not str
            or not Path(ca_file).is_file()
            or type(tls_name) is not str
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", tls_name)
        ):
            raise ValueError("invalid_worker_config")
        ssl.create_default_context(cafile=ca_file)
    elif "ca_file" in value and value["ca_file"] is not None:
        if type(value["ca_file"]) is not str or not Path(value["ca_file"]).is_file():
            raise ValueError("invalid_worker_config")
        ssl.create_default_context(cafile=value["ca_file"])

    return value


def _extract_chat_completions_output(payload: dict) -> str:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ValueError("review_output_invalid")
    if choices[0].get("finish_reason") in {"tool_calls", "function_call"}:
        raise ValueError("review_tool_calls_disallowed")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise ValueError("review_output_invalid")
    if message.get("tool_calls") or message.get("function_call"):
        raise ValueError("review_tool_calls_disallowed")
    content = message.get("content")
    if not isinstance(content, str):
        raise ValueError("review_output_invalid")
    return content


def _extract_responses_output(payload: dict) -> str:
    status = payload.get("status")
    if status is not None and status != "completed":
        raise ValueError("review_output_incomplete")
    output_items = payload.get("output")
    if isinstance(output_items, list):
        texts: list[str] = []
        for item in output_items:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if isinstance(item_type, str) and (
                item_type.endswith("_call") or item_type.endswith("_call_output")
            ):
                raise ValueError("review_tool_calls_disallowed")
            if item_type == "message":
                for part in item.get("content") or ():
                    if isinstance(part, dict) and part.get("type") in {"output_text", "text"}:
                        text = part.get("text")
                        if isinstance(text, str):
                            texts.append(text)
        if texts:
            return "".join(texts)
    output_text = payload.get("output_text")
    if isinstance(output_text, str):
        return output_text
    raise ValueError("review_output_invalid")


def _inference_endpoint_url(base_url: str, api_mode: str) -> str:
    suffix = "responses" if api_mode == "responses" else "chat/completions"
    cleaned = base_url.rstrip("/")
    parsed = urlsplit(cleaned)
    if parsed.path.rstrip("/").endswith("/v1"):
        return f"{cleaned}/{suffix}"
    return f"{cleaned}/v1/{suffix}"


def _post_bounded(client: httpx.Client, url: str, *, max_bytes: int, **kwargs) -> tuple[int, bytes]:
    with client.stream("POST", url, **kwargs) as response:
        buf = bytearray()
        for chunk in response.iter_bytes():
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ValueError("review_response_too_large")
        return response.status_code, bytes(buf)


def _build_inference_request(prompt: str, config: dict) -> tuple[str, dict]:
    api_mode = config.get("api_mode", "chat_completions")
    if api_mode not in VALID_API_MODES:
        raise ValueError("review_transport_unqualified")
    model = config["model"]
    if api_mode == "responses":
        return "/v1/responses", {
            "model": model,
            "input": prompt,
            "tools": [],
            "store": False,
            "text": {"format": {"type": "json_object"}},
            "max_output_tokens": 2500,
        }
    return "/v1/chat/completions", {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "tools": [],
        "response_format": {"type": "json_object"},
        "temperature": 0,
        "max_tokens": 2500,
    }


def http_review(prompt: str, config: dict, *, transport=None) -> str:
    """Execute one bounded, tool-free JSON review over HTTP chat/completions or responses."""
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
        raise ValueError("review_prompt_invalid")
    base_url = _validate_url(config["inference_endpoint"], require_loopback=False)
    api_mode = config.get("api_mode", "chat_completions")
    _path, request_body = _build_inference_request(prompt, config)
    target_url = _inference_endpoint_url(base_url, api_mode)
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    bearer = config.get("inference_bearer")
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    parsed_target = urlsplit(target_url)
    if transport is not None:
        verify: bool | ssl.SSLContext = True
    elif parsed_target.scheme == "https" and config.get("ca_file"):
        verify = ssl.create_default_context(cafile=config["ca_file"])
    else:
        verify = True
    with httpx.Client(
        timeout=180.0,
        follow_redirects=False,
        trust_env=False,
        transport=transport,
        verify=verify,
    ) as client:
        status_code, raw_body = _post_bounded(
            client,
            target_url,
            max_bytes=MAX_HTTP_RESPONSE_BYTES,
            json=request_body,
            headers=headers,
        )
        if status_code != 200:
            raise ValueError("review_execution_failed")
        try:
            payload = json.loads(raw_body)
        except (UnicodeDecodeError, ValueError):
            raise ValueError("review_output_invalid") from None
    if type(payload) is not dict:
        raise ValueError("review_output_invalid")
    output = (
        _extract_responses_output(payload)
        if api_mode == "responses"
        else _extract_chat_completions_output(payload)
    )
    if not isinstance(output, str) or not output.strip() or len(output.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise ValueError("review_output_invalid")
    try:
        parsed = json.loads(output)
    except ValueError:
        raise ValueError("review_output_invalid") from None
    if type(parsed) is not dict:
        raise ValueError("review_output_invalid")
    return output


native_review = http_review


def isolated_review(prompt: str, config: dict) -> str:
    """Run inference in a child process with a hard 240s wall-clock cap."""
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "infer"],
        input=prompt,
        text=True,
        capture_output=True,
        timeout=240,
        check=False,
    )
    if result.returncode or len(result.stdout.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise ValueError("review_execution_failed")
    return result.stdout


def run_once(config: dict, *, infer=isolated_review, transport=None, collect=None) -> str:
    endpoint = urlsplit(config["endpoint"])
    if transport is not None:
        verify: bool | ssl.SSLContext = True
    elif endpoint.scheme == "https" and config.get("ca_file"):
        verify = ssl.create_default_context(cafile=config["ca_file"])
    else:
        verify = True
    extensions = (
        {"sni_hostname": config.get("tls_server_name", "fixture.test")}
        if endpoint.scheme == "https"
        else {}
    )
    with httpx.Client(
        base_url=config["endpoint"],
        timeout=15,
        follow_redirects=False,
        trust_env=False,
        transport=transport,
        verify=verify,
        headers={"Authorization": "Bearer " + config["worker_bearer"]},
    ) as client:
        claim_status, claim_raw = _post_bounded(
            client,
            "/internal/commitment-review/claim",
            max_bytes=MAX_PROMPT_BYTES,
            extensions=extensions,
            headers={"X-Radhouse-Research": "v1"},
        )
        if claim_status == 409:
            try:
                if json.loads(claim_raw).get("error") == "responsibility_paused":
                    return "paused"
            except (UnicodeDecodeError, ValueError):
                pass
            raise ValueError("review_claim_rejected")
        if claim_status != 200:
            raise ValueError("review_claim_failed")
        value = json.loads(claim_raw)
        if value.get("status") in {"unchanged", "running", "budget_wait"}:
            return value["status"]
        if value.get("status") != "claimed" or not isinstance(value.get("prompt"), str):
            raise ValueError("invalid_review_claim")
        failed = False
        try:
            prompt = value["prompt"]
            if value.get("research_requests"):
                collector = collect or research_module().collect_requests
                packet = collector(value["research_requests"], config)
                ev_status, ev_raw = _post_bounded(
                    client,
                    "/internal/commitment-review/research",
                    max_bytes=MAX_PROMPT_BYTES,
                    extensions=extensions,
                    json={"review_id": value["review_id"], "evidence": packet},
                )
                if ev_status != 200:
                    raise ValueError("research_submission_failed")
                prompt = json.loads(ev_raw)["prompt"]
            output = infer(prompt, config)
        except Exception:
            failed, output = True, ""
        comp_status, comp_raw = _post_bounded(
            client,
            "/internal/commitment-review/complete",
            max_bytes=MAX_HTTP_RESPONSE_BYTES,
            extensions=extensions,
            json={"review_id": value["review_id"], "output": output, "failed": failed},
        )
        if comp_status != 200:
            raise ValueError("review_completion_failed")
        status = json.loads(comp_raw).get("status")
        if failed or status not in {"quiet", "ready", "stale"}:
            raise ValueError("review_failed")
        return status


def run_loop(
    config: dict,
    *,
    interval_seconds: int | None = None,
    max_iterations: int | None = None,
    sleep=time.sleep,
    infer=isolated_review,
    transport=None,
    collect=None,
) -> list[str]:
    """External hourly loop replacing Hermes-internal cron.jobs provisioning."""
    interval = interval_seconds if interval_seconds is not None else int(config.get("interval_seconds", DEFAULT_INTERVAL_SECONDS))
    if interval < 1:
        raise ValueError("invalid_worker_interval")
    outcomes: list[str] = []
    iteration = 0
    while max_iterations is None or iteration < max_iterations:
        try:
            outcomes.append(run_once(config, infer=infer, transport=transport, collect=collect))
        except Exception:
            outcomes.append("error")
        iteration += 1
        if max_iterations is None or iteration < max_iterations:
            sleep(interval)
    return outcomes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "infer", "loop"), nargs="?", default="run")
    parser.add_argument("--interval", type=int, default=None)
    args = parser.parse_args(argv)
    try:
        config = configuration()
        if args.action == "infer":
            prompt = sys.stdin.read(MAX_PROMPT_BYTES + 1)
            if len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
                raise ValueError("review_prompt_too_large")
            with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                output = http_review(prompt, config)
            print(output)
        elif args.action == "loop":
            run_loop(config, interval_seconds=args.interval)
        else:
            run_once(config)
            print("[SILENT]")
        return 0
    except Exception:
        print("Radhouse commitment review failed; inspect its coverage status.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
