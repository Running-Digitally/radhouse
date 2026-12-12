"""Read the operator's upper bound on chat tools, without importing plugin code.

These records establish what the operator installed and selected. Plugins run
as Hermes and must be trusted independently of this per-turn allowlist.
"""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import stat

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError


_NAME = r"[a-z0-9][a-z0-9_-]{0,63}"
_GRANT = re.compile(rf"({_NAME})@([0-9a-f]{{40}}):([A-Za-z][A-Za-z0-9_-]{{0,127}})")
_RESERVED = {"radhouse", "providers", "model-providers"}
# Hermes v1.0.0 tools/toolsets.py, native dispatch helpers and Radhouse's
# protected tools. Recheck against the runtime when advancing the source pin.
_NATIVE = frozenset("""
annotate_preview clarify close_terminal computer_use cronjob_manage delegate_task
desktop_preview desktop_project discord discord_admin drive_preview execute_code
focus_pane gui_tour image_generate manage_catalog manage_connections memory patch
process_manage react_to_message read_file read_terminal read_window_below search_files
session_search set_theme setup_beat show_tip skill_manage skill_view skills_list
terminal text_to_speech todo_list video_analyze video_generate vision_analyze
web_extract web_search write_file x_search xai_video_edit xai_video_extend
send_message shell exec execute run_command document_search document_read file_share
""".split())
_RESERVED_PREFIXES = ("browser_", "computer_", "document_", "kanban_", "mcp_",
                      "owner_", "radhouse_", "terminal_", "tool_", "vault_")


def _distinct_mapping(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def _read(home, *parts):
    """Follow neither directory links nor leaf links. Never block on a FIFO."""
    with ExitStack() as opened:
        directory = None
        for component in (home, *parts[:-1]):
            directory = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=directory)
            opened.callback(os.close, directory)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
        opened.callback(os.close, fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 2_097_152:
            raise ValueError
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(info.st_size + 1)
        if len(raw) != info.st_size:
            raise ValueError
    if parts[-1].endswith(".json"):
        result = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_distinct_mapping)
    else:
        parser = YAML(typ="safe")
        parser.version = (1, 1)  # Match Hermes' manifest and configuration loader.
        result = parser.load(raw)
    if not isinstance(result, dict):
        raise ValueError
    return result


def _names(data, field):
    names = data.get(field, [])
    if not isinstance(names, list) or not all(isinstance(item, str) and item == item.strip() for item in names):
        raise ValueError
    return set(names)


def _safe_surface(row, manifest):
    # No auto-loading providers, built-in replacements or additional
    # capability consent through a non-interactive channel.
    tools = _names(row, "tools") | _names(manifest, "provides_tools")
    hooks = _names(row, "hooks") | _names(manifest, "provides_hooks")
    protected = _RESERVED | {"google", "github-copilot"}
    if (row.get("category") == "models" or row["name"] in protected
            or manifest.get("name") in protected or manifest.get("kind", "standalone") != "standalone"
            or _names(manifest, "capabilities") or "pre_tool_call" in hooks
            or any(tool.lower().replace("-", "_") in _NATIVE
                   or tool.lower().replace("-", "_").startswith(_RESERVED_PREFIXES)
                   for tool in tools)):
        raise ValueError


def _settings(config, key):
    settings = config.get("entries", {}).get(key, {})
    if (settings.get("enabled", True) is not True or settings.get("allow_tool_override")
            or settings.get("granted_capabilities")):
        raise ValueError


def _installed_key(name, pin, row, metadata):
    matches = [(key, record) for key, record in metadata.items()
               if isinstance(record, dict) and isinstance(record.get("catalog"), dict)
               and record["catalog"].get("name") == name]
    if len(matches) != 1:
        raise ValueError
    key, record = matches[0]
    catalog = record["catalog"]
    if (not re.fullmatch(_NAME, key) or key in _RESERVED or name in _RESERVED
            or row["tier"] not in {"official", "verified", "community"}
            or record.get("allow_removed") or record.get("pinned") is not True
            or record["revision"] != pin or row["sha"] != pin or catalog["pin"] != pin
            or any(catalog[field] != row[field] for field in ("sha", "repo", "tier"))):
        raise ValueError
    return key


def _installed_tools(home, name, pin, row, metadata, config):
    key = _installed_key(name, pin, row, metadata)
    enabled = _names(config, "enabled")
    disabled = _names(config, "disabled")
    _settings(config, key)
    if (not {"radhouse", key} <= enabled or {"radhouse", key, name} & disabled
            or config.get("entries", {}).get("radhouse", {}).get("enabled", True) is not True):
        raise ValueError
    manifest = _read(home, "plugins", key, "plugin.yaml")
    _safe_surface(row, manifest)
    if manifest["name"] != key:
        raise ValueError
    return _names(manifest, "provides_tools") & _names(row, "tools")


def available_tools(home: Path, catalog_rows: list[dict], grants: str) -> dict[str, list[str]]:
    """Return only explicitly named grants. Any stale or ambiguous grant closes the whole set."""
    if not grants or not isinstance(grants, str) or len(grants) > 2048 or grants.count(",") >= 8:
        return {}
    try:
        config = _read(home, "config.yaml")["plugins"]
        metadata = _read(home, "plugins", ".install-metadata.json")
        result, eligible, seen = {}, {}, set()
        for raw in grants.split(","):
            match = _GRANT.fullmatch(raw.strip())
            if not match:
                return {}
            name, pin, tool = match.groups()
            normalized = tool.lower().replace("-", "_")
            if normalized in _NATIVE or normalized.startswith(_RESERVED_PREFIXES) or normalized in seen:
                return {}
            if (name, pin) not in eligible:
                row, = (item for item in catalog_rows if item["name"] == name)
                eligible[name, pin] = _installed_tools(home, name, pin, row, metadata, config)
            if tool not in eligible[name, pin]:
                return {}
            seen.add(normalized)
            result.setdefault(name, []).append(tool)
        return {name: sorted(tools) for name, tools in result.items()}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, YAMLError):
        return {}
