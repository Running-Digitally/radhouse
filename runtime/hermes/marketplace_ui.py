"""Noninteractive plugin lifecycle for authenticated Radhouse owner requests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import runpy
import sys
from types import SimpleNamespace


BASE = Path(__file__).resolve().parent
checks = SimpleNamespace(**runpy.run_path(str(BASE / "marketplace_grants.py")))
INVALID = (OSError, KeyError, ValueError, TypeError, AttributeError, RecursionError,
           OverflowError, checks.YAMLError)
CHANGES = {"install": (None, "installed"), "enable": ("installed", "enabled"),
           "disable": ("enabled", "installed")}


def _copilot(row):
    return (row["name"] == "github-copilot" and row.get("category") == "models"
            and row["tier"] == "community"
            and row["repo"] == "https://github.com/NousResearch/hermes-labs-plugins"
            and row["sha"] == "f9fd3a3f3990369e7a8b01eccc7fd2eba9f10bc7")


def _review(row, manifest):
    if not _copilot(row):
        return checks._safe_surface(row, manifest)
    if manifest and (manifest.get("name") != "github-copilot"
                     or manifest.get("kind") != "model-provider"
                     or manifest.get("version") != "1.0.1"
                     or any(manifest.get(f) for f in ("provides_tools", "provides_hooks",
                                                      "provides_middleware", "capabilities"))):
        raise ValueError


def installed_state(home: Path, rows: list[dict]) -> dict[str, str]:
    """Show only exact recorded native installs. Unlisted names are install candidates."""
    try:
        config = checks._read(home, "config.yaml")["plugins"]
        enabled, disabled = checks._names(config, "enabled"), checks._names(config, "disabled")
        if ("radhouse" not in enabled or "radhouse" in disabled
                or config.get("entries", {}).get("radhouse", {}).get("enabled", True) is not True):
            raise ValueError
        try:
            records = checks._read(home, "plugins", ".install-metadata.json")
        except FileNotFoundError:
            records = {}
        installed = {record["catalog"].get("name") for record in records.values()
                     if isinstance(record, dict) and isinstance(record.get("catalog"), dict)}
        if (home / "plugins").is_symlink():
            raise ValueError
        local = set(os.listdir(home / "plugins"))
    except INVALID:
        return {row["name"]: "blocked" for row in rows}
    states = {}
    seen = set()
    for row in rows:
        name = row["name"]
        try:
            if name in seen or not re.fullmatch(checks._NAME, name):
                raise ValueError
            seen.add(name)
            _review(row, {})
            if name not in installed:
                if name in local or name in enabled:
                    raise ValueError
                continue
            key = checks._installed_key(name, row["sha"], row, records)
            checks._settings(config, key)
            manifest = checks._read(home, "plugins", key, "plugin.yaml")
            if manifest.get("name") != key:
                raise ValueError
            _review(row, manifest)
            active = (key in enabled or _copilot(row)) and not {key, name} & disabled
            states[name] = "enabled" if active else "installed"
        except INVALID:
            states[name] = "blocked"
    return states


def apply_change(home, row, action, mp, cli, installer):
    """Verify immutable image metadata against the installer's input at the point of use."""
    name, sha = mp.plugin_name(row["name"]), mp.review_sha(row["sha"])
    before, after = CHANGES[action]
    if installed_state(home, [row]).get(name) != before:
        raise ValueError
    entry = mp.catalog_entries(mp.CATALOG)[name]
    if mp.public_row(entry) != row or (_copilot(row) and not mp.is_copilot(entry)):
        raise ValueError
    if action == "install":
        def review(manifest, tree):
            # Check the actual native manifest again before Hermes publishes
            # the scanned tree. A listing alone cannot prove activation mode.
            key = mp.plugin_name(manifest["name"])
            if (not (tree / "plugin.yaml").is_file() or (tree / "plugin.yaml").is_symlink()
                    or (tree / "plugin.json").exists()):
                raise ValueError
            checks._settings(checks._read(home, "config.yaml")["plugins"], key)
            _review(row, manifest)

        mp.install(entry, cli, installer, review=review)
    elif action == "enable":
        mp.enable(entry, cli, installer)
    else:
        cli.cmd_disable(mp.installed_target(cli, name).name)
    if action == "install" and _copilot(row):
        after = "enabled"
    if installed_state(home, [row]).get(name) != after:
        raise ValueError


def main(argv):
    if len(argv) != 3 or argv[0] not in CHANGES or sys.stdin.isatty():
        return 2
    action, name, sha = argv
    if not re.fullmatch(checks._NAME, name) or not re.fullmatch(r"[a-f0-9]{40}", sha):
        return 2
    home = Path(os.environ["HERMES_HOME"])
    rows = json.loads((BASE / "marketplace.json").read_text(encoding="utf-8"))
    row, = (item for item in rows if item["name"] == name)
    if row["sha"] != sha:
        return 2
    mp = SimpleNamespace(**runpy.run_path(str(BASE / "marketplace.py")))
    sys.path.insert(0, str(mp.HERMES_ROOT))
    from hermes_cli import plugins_cmd, plugins_cmd_catalog
    apply_change(home, row, action, mp, plugins_cmd, plugins_cmd_catalog)
    return 0


if __name__ == "__main__":
    # The web caller consumes only exit status. Never relay arbitrary plugin,
    # package-manager or installer output to a browser.
    with open(os.devnull, "r+b") as sink:
        for descriptor in (0, 1, 2):
            os.dup2(sink.fileno(), descriptor)
        try:
            status = main(sys.argv[1:])
        except (Exception, SystemExit):
            status = 1
    raise SystemExit(status)
