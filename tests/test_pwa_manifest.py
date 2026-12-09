"""Validate the installable PWA manifest structure, palette, SVG marks, and metadata-stripped PNG icons."""
from __future__ import annotations

import json
from pathlib import Path
import re
import struct
import sys
import xml.etree.ElementTree as ET


REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / "src" / "radhouse" / "chat" / "static" / "manifest.webmanifest"
BRAND_DIR = REPO_ROOT / "brand"
STATIC_BRAND_DIR = REPO_ROOT / "src" / "radhouse" / "chat" / "static" / "brand"
HEX_COLOR = re.compile(r"^#[0-9a-f]{6}$")
VALID_PURPOSES = {"any", "maskable", "monochrome"}
CRITICAL_PNG_CHUNKS = {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"}


def _load_manifest() -> dict:
    raw = MANIFEST_PATH.read_text(encoding="utf-8")
    data = json.loads(raw)
    assert isinstance(data, dict)
    return data


def _assert_same_origin_path(value: object) -> str:
    assert isinstance(value, str) and value.startswith("/")
    assert not value.startswith("//")
    assert ":" not in value
    assert ".." not in value.split("/")
    return value


def _inspect_png(path: Path) -> tuple[int, int, set[bytes]]:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import public_privacy

    raw = path.read_bytes()
    chunks = list(public_privacy.png_chunks(raw))
    kinds = {kind for kind, _, _ in chunks}
    ihdr = next(data for kind, data, _ in chunks if kind == b"IHDR")
    width, height = struct.unpack(">II", ihdr[:8])
    assert public_privacy.metadata(raw, ".png") == b""
    return width, height, kinds


def test_manifest_exists_and_is_bounded_json() -> None:
    assert MANIFEST_PATH.is_file()
    raw = MANIFEST_PATH.read_bytes()
    assert 0 < len(raw) < 8192
    data = json.loads(raw.decode("utf-8"))
    assert isinstance(data, dict)


def test_manifest_identity_display_and_palette() -> None:
    manifest = _load_manifest()
    assert manifest["id"] == "/"
    assert manifest["name"] == "Radhouse"
    assert manifest["short_name"] == "Radhouse"
    assert len(manifest["short_name"]) <= 12
    assert isinstance(manifest["description"], str) and manifest["description"].strip()
    assert manifest["lang"] == "en"
    assert manifest["dir"] == "ltr"
    assert manifest["start_url"] == "/"
    assert manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["background_color"] == "#f3efe5"
    assert manifest["theme_color"] == "#315d4b"
    assert HEX_COLOR.fullmatch(manifest["background_color"])
    assert HEX_COLOR.fullmatch(manifest["theme_color"])
    assert manifest["categories"] == ["productivity", "utilities"]


def test_manifest_paths_are_same_origin_relative() -> None:
    manifest = _load_manifest()
    for field in ("id", "start_url", "scope"):
        _assert_same_origin_path(manifest[field])
    for icon in manifest["icons"]:
        _assert_same_origin_path(icon["src"])


def test_manifest_icons_reference_verified_brand_svgs_and_pngs() -> None:
    manifest = _load_manifest()
    icons = manifest["icons"]
    assert isinstance(icons, list) and len(icons) >= 4
    referenced_sources: set[str] = set()
    purposes_seen: set[str] = set()
    png_sizes: dict[str, str] = {}
    for icon in icons:
        assert isinstance(icon, dict)
        src = _assert_same_origin_path(icon["src"])
        assert src.startswith("/workspace-assets/")
        purpose = icon["purpose"]
        assert isinstance(purpose, str) and purpose in VALID_PURPOSES
        purposes_seen.add(purpose)
        referenced_sources.add(src)
        asset_name = src.removeprefix("/workspace-assets/")
        assert "/" not in asset_name
        if icon["type"] == "image/svg+xml":
            assert icon["sizes"] == "any"
            brand_svg = BRAND_DIR / asset_name
            assert brand_svg.is_file(), f"Missing canonical brand SVG for {src}: {brand_svg}"
            root = ET.fromstring(brand_svg.read_text(encoding="utf-8"))
            assert root.tag.endswith("svg")
        elif icon["type"] == "image/png":
            png_path = STATIC_BRAND_DIR / asset_name
            assert png_path.is_file(), f"Missing PWA PNG asset for {src}: {png_path}"
            width, height, kinds = _inspect_png(png_path)
            assert icon["sizes"] == f"{width}x{height}"
            assert kinds <= CRITICAL_PNG_CHUNKS
            png_sizes[src] = icon["sizes"]
        else:
            raise AssertionError(f"Unexpected icon MIME type: {icon['type']}")
    assert "/workspace-assets/favicon.svg" in referenced_sources
    assert "/workspace-assets/radhouse-mark.svg" in referenced_sources
    assert png_sizes["/workspace-assets/icon-192.png"] == "192x192"
    assert png_sizes["/workspace-assets/icon-512.png"] == "512x512"
    assert {"any", "maskable"} <= purposes_seen


def test_pwa_png_icons_have_exact_dimensions_and_zero_metadata() -> None:
    expected = {
        "apple-touch-icon.png": (180, 180),
        "icon-192.png": (192, 192),
        "icon-512.png": (512, 512),
    }
    for name, (exp_w, exp_h) in expected.items():
        path = STATIC_BRAND_DIR / name
        assert path.is_file(), f"Missing PNG icon: {path}"
        width, height, kinds = _inspect_png(path)
        assert (width, height) == (exp_w, exp_h)
        assert kinds <= CRITICAL_PNG_CHUNKS


def test_manifest_has_no_external_or_personal_references() -> None:
    raw = MANIFEST_PATH.read_text(encoding="utf-8").lower()
    for forbidden in ("http://", "https://", "data:", "sati.sh", "satishsurath", "runningdigitally"):
        assert forbidden not in raw


def test_app_serves_pwa_manifest_index_links_and_brand_icons(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from radhouse.chat.app import create_app
    from radhouse.chat.service import ChatService
    from radhouse.chat.store import ChatStore
    from tests.test_minimal_chat import SyntheticAuth, SyntheticHermes

    hermes = SyntheticHermes()
    store = ChatStore(tmp_path / "chat.sqlite3")
    service = ChatService(store, hermes.client, owner_id="alice", clock=lambda: 1000)
    try:
        with TestClient(create_app(SyntheticAuth(), service), base_url="http://127.0.0.1") as client:
            index = client.get("/")
            assert index.status_code == 200
            assert '<link rel="manifest" href="/manifest.webmanifest">' in index.text
            assert '<meta name="theme-color" content="#315d4b">' in index.text
            assert '<link rel="icon" href="/workspace-assets/favicon.svg" type="image/svg+xml">' in index.text
            assert '<link rel="apple-touch-icon" sizes="180x180" href="/workspace-assets/apple-touch-icon.png">' in index.text
            # Verify --no-totp compatibility: TOTP field must not force HTML required.
            totp_tag = re.search(r'<input[^>]*id="totp"[^>]*>', index.text)
            assert totp_tag is not None
            assert "required" not in totp_tag.group(0)

            manifest_resp = client.get("/manifest.webmanifest")
            assert manifest_resp.status_code == 200
            assert manifest_resp.headers["content-type"].startswith("application/manifest+json")
            assert manifest_resp.json() == _load_manifest()

            for icon in ("favicon.svg", "radhouse-mark.svg"):
                resp = client.get(f"/workspace-assets/{icon}")
                assert resp.status_code == 200
                assert resp.headers["content-type"].startswith("image/svg+xml")
                assert resp.content == (BRAND_DIR / icon).read_bytes()

            for icon in ("apple-touch-icon.png", "icon-192.png", "icon-512.png"):
                resp = client.get(f"/workspace-assets/{icon}")
                assert resp.status_code == 200
                assert resp.headers["content-type"].startswith("image/png")
                assert resp.content == (STATIC_BRAND_DIR / icon).read_bytes()

            missing = client.get("/workspace-assets/radhouse-logo.svg")
            assert missing.status_code == 404
    finally:
        hermes.client.close()
