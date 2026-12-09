"""Bounded, credential-free public web collection for owner-approved questions.

Decoupled from Hermes internals: uses direct global-IPv4-guarded HTTPS keyless search
and page extraction with zero Hermes imports or SHA-256 locks, preserving
research_contract.validate_packet.
"""
from __future__ import annotations

import contextlib
from html.parser import HTMLParser
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

import httpx


DEFAULT_SEARCH_URL = "https://html.duckduckgo.com/html/"
MAX_PAGE_BYTES = 262_144
REQUEST_TIMEOUT_SECONDS = 15.0
USER_AGENT = "Radhouse-PublicResearch/2.0"

# Retained as a minimal JSON config template for isolated subprocess parity.
WEB_CONFIG = {
    "web": {
        "backend": "keenable",
        "search_backend": "keenable",
        "extract_backend": "keenable",
        "keyless_fallback": True,
        "keyless_rescue": False,
        "cache_enabled": False,
    }
}


def contract_path() -> Path:
    adjacent = Path(__file__).with_name("research_contract.py")
    if adjacent.is_file():
        return adjacent
    return Path(__file__).parents[2] / "src/radhouse/chat/research_contract.py"


def load_contract():
    spec = importlib.util.spec_from_file_location("radhouse_public_research_contract", contract_path())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


contract = load_contract()


def _is_strictly_public_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return (
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


def resolve_public_ipv4(url: str, *, resolver=socket.getaddrinfo) -> list[str] | None:
    """Resolve hostname once, verify every returned IP is strictly public, and return global IPv4 list."""
    if not contract.public_url(url):
        return None
    parsed = urlsplit(url)
    hostname = parsed.hostname
    if not hostname:
        return None
    port = parsed.port or 443
    try:
        all_rows = resolver(hostname, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
        if not all_rows:
            return None
        v4_ips: list[str] = []
        for row in all_rows:
            addr = ipaddress.ip_address(row[4][0])
            if not _is_strictly_public_ip(addr):
                return None
            if isinstance(addr, ipaddress.IPv4Address):
                v4_ips.append(str(addr))
        if not v4_ips:
            return None
        return list(dict.fromkeys(v4_ips))
    except (ValueError, OSError):
        return None


def public_address(url: str, *, resolver=socket.getaddrinfo) -> bool:
    """Require a safe public HTTPS URL whose resolved addresses are strictly public and include global IPv4."""
    return bool(resolve_public_ipv4(url, resolver=resolver))


def _pin_url_to_ip(url: str, pinned_ip: str) -> tuple[str, dict[str, str], dict[str, str]]:
    parsed = urlsplit(url)
    host_header = parsed.netloc
    port = parsed.port
    pinned_netloc = f"{pinned_ip}:{port}" if port is not None else pinned_ip
    pinned_url = parsed._replace(netloc=pinned_netloc).geturl()
    return pinned_url, {"Host": host_header}, {"sni_hostname": parsed.hostname or ""}


def _prepare_request_target(
    base_url: str,
    *,
    query_string: str | None = None,
    transport=None,
    address_check=public_address,
    resolver=None,
) -> tuple[str, dict[str, str], dict[str, str]] | None:
    if transport is not None and resolver is None:
        if not address_check(base_url):
            return None
        full = f"{base_url}?{query_string}" if query_string else base_url
        return full, {}, {}
    if address_check is not public_address and not address_check(base_url):
        return None
    ips = resolve_public_ipv4(base_url, resolver=resolver or socket.getaddrinfo)
    if not ips:
        return None
    full = f"{base_url}?{query_string}" if query_string else base_url
    return _pin_url_to_ip(full, ips[0])


def clipped(value: str, size: int) -> str:
    return value.encode("utf-8")[:size].decode("utf-8", errors="ignore").strip()


class _TextExtractor(HTMLParser):
    """Minimal stdlib HTML-to-text & title/link extractor."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._current_href: str | None = None
        self._current_link_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in {"script", "style", "noscript", "svg", "template"}:
            self._skip_depth += 1
            return
        if lower == "title":
            self._in_title = True
        if lower == "a" and self._skip_depth == 0:
            href = dict(attrs).get("href")
            if isinstance(href, str) and href:
                self._current_href = href
                self._current_link_text = []

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in {"script", "style", "noscript", "svg", "template"} and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if lower == "title":
            self._in_title = False
        if lower == "a" and self._current_href is not None:
            self.links.append((self._current_href, " ".join("".join(self._current_link_text).split())))
            self._current_href = None
            self._current_link_text = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._current_href is not None:
            self._current_link_text.append(data)
        self.text_parts.append(data)

    @property
    def title(self) -> str:
        return " ".join("".join(self.title_parts).split())

    @property
    def text(self) -> str:
        return " ".join("".join(self.text_parts).split())


def _extract_ddg_target(href: str) -> str | None:
    if not isinstance(href, str):
        return None
    href = href.strip()
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlsplit(href)
    if parsed.query and "uddg" in parsed.query:
        targets = parse_qs(parsed.query).get("uddg")
        if targets:
            candidate = unquote(targets[0])
            parts = urlsplit(candidate)
            if parts.scheme == "https" and parts.hostname:
                # Strip query/fragment because research_contract.public_url forbids them.
                return parts._replace(query="", fragment="").geturl()
        return None
    if parsed.scheme == "https" and parsed.hostname:
        if parsed.hostname.lower().endswith("duckduckgo.com"):
            return None
        return href
    return None


def direct_search(
    query: str,
    *,
    limit: int = 3,
    transport=None,
    address_check=public_address,
    search_url: str = DEFAULT_SEARCH_URL,
    resolver=None,
) -> str:
    """Keyless, global-IPv4-guarded public search returning bounded candidate URLs."""
    prepared = _prepare_request_target(
        search_url,
        query_string=urlencode({"q": query}),
        transport=transport,
        address_check=address_check,
        resolver=resolver,
    )
    if prepared is None:
        return json.dumps({"success": False, "data": {"served_by": contract.PROVIDER, "web": []}})
    target_url, extra_headers, extensions = prepared
    try:
        with httpx.Client(
            timeout=REQUEST_TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/json"},
        ) as client:
            with client.stream("GET", target_url, headers=extra_headers, extensions=extensions) as response:
                if response.status_code != 200:
                    return json.dumps({"success": False, "data": {"served_by": contract.PROVIDER, "web": []}})
                content_type = response.headers.get("content-type", "").lower()
                buf = bytearray()
                for chunk in response.iter_bytes():
                    buf.extend(chunk)
                    if len(buf) >= MAX_PAGE_BYTES:
                        break
                raw = bytes(buf[:MAX_PAGE_BYTES])
    except Exception:
        return json.dumps({"success": False, "data": {"served_by": contract.PROVIDER, "web": []}})

    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    if "json" in content_type:
        try:
            payload = json.loads(raw.decode("utf-8", errors="ignore"))
        except ValueError:
            payload = {}
        raw_items = (payload.get("data") or {}).get("web") if isinstance(payload, dict) else None
        if isinstance(raw_items, list):
            for entry in raw_items:
                if not isinstance(entry, dict):
                    continue
                candidate = entry.get("url")
                if isinstance(candidate, str) and candidate not in seen:
                    seen.add(candidate)
                    rows.append({"url": candidate, "title": str(entry.get("title") or "")})
                    if len(rows) >= limit:
                        break
    else:
        parser = _TextExtractor()
        parser.feed(raw.decode("utf-8", errors="ignore"))
        for href, label in parser.links:
            candidate = _extract_ddg_target(href)
            if not candidate or candidate in seen:
                continue
            if not contract.public_url(candidate):
                continue
            seen.add(candidate)
            rows.append({"url": candidate, "title": label or (urlsplit(candidate).hostname or "")})
            if len(rows) >= limit:
                break

    return json.dumps({"success": True, "data": {"served_by": contract.PROVIDER, "web": rows}})


def direct_extract(
    urls: list[str],
    *,
    char_limit: int = 16000,
    transport=None,
    address_check=public_address,
    resolver=None,
) -> str:
    """Direct global-IPv4-guarded HTTPS extraction with pinned IP connect, zero redirects, and bounded reads."""
    results: list[dict[str, object]] = []
    with httpx.Client(
        timeout=REQUEST_TIMEOUT_SECONDS,
        follow_redirects=False,
        trust_env=False,
        transport=transport,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain;q=0.9"},
    ) as client:
        for url in urls[: contract.MAX_SOURCES]:
            prepared = _prepare_request_target(
                url,
                transport=transport,
                address_check=address_check,
                resolver=resolver,
            )
            if prepared is None:
                results.append({"url": url, "error": "address_rejected"})
                continue
            target_url, extra_headers, extensions = prepared
            try:
                with client.stream("GET", target_url, headers=extra_headers, extensions=extensions) as response:
                    if response.status_code != 200 or str(response.url) != target_url:
                        results.append({"url": url, "error": "status_or_redirect_rejected"})
                        continue
                    buf = bytearray()
                    for chunk in response.iter_bytes():
                        buf.extend(chunk)
                        if len(buf) >= MAX_PAGE_BYTES:
                            break
                content_type = response.headers.get("content-type", "").lower()
                decoded = bytes(buf[:MAX_PAGE_BYTES]).decode("utf-8", errors="ignore")
                if "html" in content_type or "<html" in decoded[:512].lower():
                    parser = _TextExtractor()
                    parser.feed(decoded)
                    text = parser.text[:char_limit]
                    title = parser.title
                else:
                    text = re.sub(r"\s+", " ", decoded).strip()[:char_limit]
                    title = urlsplit(url).hostname or ""
                results.append({"url": url, "title": title, "content": text})
            except Exception:
                results.append({"url": url, "error": "fetch_failed"})
    return json.dumps({"results": results})


def search_candidates(found: dict, address_check) -> dict[str, str]:
    candidates: dict[str, str] = {}
    for row in found.get("data", {}).get("web", [])[:3]:
        url = row.get("url")
        if address_check(url):
            candidates[url] = row.get("title") or urlsplit(url).hostname
        if len(candidates) == contract.MAX_SOURCES:
            break
    return candidates


def collect_one(request: dict, search, extract, *, address_check=public_address, clock=time.time) -> dict:
    result = {
        "commitment_id": request["commitment_id"],
        "provider": contract.PROVIDER,
        "coverage": "unavailable",
        "checked_at": clock(),
        "sources": [],
    }
    query = request["query"]
    if not isinstance(query, str) or not 5 <= len(query) <= 300 or any(ord(c) < 32 for c in query):
        raise ValueError("invalid_public_question")
    found = json.loads(search(query, limit=3))
    if not found.get("success") or found.get("data", {}).get("served_by") not in {None, contract.PROVIDER}:
        return result
    candidates = search_candidates(found, address_check)
    if not candidates:
        return result
    pages = json.loads(extract(list(candidates), char_limit=16000)).get("results", [])
    seen: set[str] = set()
    for page in pages:
        url, content = page.get("url"), page.get("content")
        # Reject redirected identities. No follow-up extraction or model-chosen URLs.
        if url not in candidates or url in seen or page.get("error") or not isinstance(content, str) or not content.strip():
            continue
        text = clipped(content, contract.MAX_TEXT)
        title = clipped(str(page.get("title") or candidates[url]), 200)
        result["sources"].append({"id": contract.source_id(url, text), "url": url, "title": title, "text": text})
        seen.add(url)
    if result["sources"]:
        result["coverage"] = "partial"
    result["checked_at"] = clock()
    return result


def direct_collect(
    request: dict,
    _root: Path | None = None,
    *,
    search=None,
    extract=None,
    address_check=public_address,
    clock=time.time,
) -> dict:
    """Run direct keyless global-IPv4-guarded public research without Hermes core."""
    search_fn = search or (lambda query, limit=3: direct_search(query, limit=limit, address_check=address_check))
    extract_fn = extract or (lambda urls, char_limit=16000: direct_extract(urls, char_limit=char_limit, address_check=address_check))
    return collect_one(request, search_fn, extract_fn, address_check=address_check, clock=clock)


native_collect = direct_collect


def collect_requests(requests: list[dict], config: dict | None = None, *, run=subprocess.run, clock=time.time) -> dict:
    if type(requests) is not list or not 1 <= len(requests) <= 3:
        raise ValueError("invalid_research_requests")
    items: list[dict] = []
    for request in requests:
        if type(request) is not dict or set(request) != {"commitment_id", "query"}:
            raise ValueError("invalid_research_request")
        fallback = {
            "commitment_id": request["commitment_id"],
            "provider": contract.PROVIDER,
            "coverage": "unavailable",
            "checked_at": clock(),
            "sources": [],
        }
        with tempfile.TemporaryDirectory(prefix="radhouse-public-research-") as directory:
            home = Path(directory)
            (home / "config.yaml").write_text(json.dumps(WEB_CONFIG), encoding="utf-8")
            # No inherited HOME, tokens, proxy, owner config, or PYTHONPATH.
            env = {
                "HOME": directory,
                "HERMES_HOME": directory,
                "PATH": "/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "PYTHONNOUSERSITE": "1",
            }
            try:
                cmd = [sys.executable, "-I", str(Path(__file__).resolve())]
                response = run(
                    cmd,
                    input=json.dumps(request),
                    text=True,
                    capture_output=True,
                    env=env,
                    cwd=directory,
                    timeout=65,
                    check=False,
                )
                if response.returncode or len(response.stdout.encode("utf-8")) > 16000:
                    raise ValueError("public_research_failed")
                item = json.loads(response.stdout)
                contract.validate_packet({"items": [item]}, [request], fallback["checked_at"], clock())
            except (ValueError, TypeError, KeyError, OSError, subprocess.TimeoutExpired):
                item = {**fallback, "checked_at": clock()}
            items.append(item)
    return {"items": items}


def main() -> int:
    try:
        request = json.loads(sys.stdin.read(2001))
        with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            result = direct_collect(request)
        print(json.dumps(result))
        return 0
    except Exception:
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
