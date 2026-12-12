"""Owner lifecycle tests use temporary profiles and never import installed plugins."""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from runtime.hermes import marketplace_ui as ui
from runtime.hermes.marketplace_grants import available_tools
from scripts import marketplace as mp
from tests.test_marketplace import GRANT, PIN, entry, home


def test_status_reads_exact_installs_and_matches_native_alias(home, entry):
    row = mp.public_row(entry)
    rows = [row, dict(row, name="fresh"), dict(row, name="fixture")]
    assert ui.installed_state(home, rows) == {"demo": "enabled", "fixture": "blocked"}
    (home / "config.yaml").write_text(
        "plugins:\n  enabled: [radhouse]\n  disabled: [fixture]\n")
    assert ui.installed_state(home, [row]) == {"demo": "installed"}
    assert ui.installed_state(home, [row, row]) == {"demo": "blocked"}
    assert ui.installed_state(home, [dict(row, sha="b" * 40)]) == {"demo": "blocked"}
    (home / "plugins/fixture/plugin.yaml").unlink()
    assert ui.installed_state(home, [row]) == {"demo": "blocked"}


@pytest.mark.parametrize("changes", [
    {"category": "models"}, {"name": "google"}, {"name": "github-copilot"},
    {"name": "radhouse"}, {"name": "../escape"}, {"hooks": ["pre_tool_call"]},
    {"tools": ["READ-FILE"]}, {"tools": ["browser_search"]},
])
def test_blocks_protected_entries_even_before_install(home, entry, changes):
    row = dict(mp.public_row(entry), **changes)
    assert ui.installed_state(home, [row]) == {row["name"]: "blocked"}


@pytest.mark.parametrize("extra", [
    "kind: model-provider", "kind: platform", "capabilities: [tools.override]",
    "capabilities: [new.capability]", "provides_hooks: [pre_tool_call]",
    "provides_tools: [browser_open]", "name: radhouse",
])
def test_manifest_restrictions_apply_to_web_and_tool_grants(home, entry, extra):
    row = mp.public_row(entry)
    manifest = home / "plugins/fixture/plugin.yaml"
    manifest.write_text(manifest.read_text() + extra + "\n")
    assert ui.installed_state(home, [row]) == {"demo": "blocked"}
    assert available_tools(home, [row], GRANT) == {}


def test_missing_or_unreadable_configuration_blocks_all(home, entry):
    rows = [mp.public_row(entry), dict(mp.public_row(entry), name="fresh")]
    expected = {"demo": "blocked", "fresh": "blocked"}
    (home / "plugins/.install-metadata.json").write_text("[]")
    assert ui.installed_state(home, rows) == expected
    (home / "plugins/.install-metadata.json").unlink()
    (home / "config.yaml").write_text("plugins:\n  enabled: [fixture]\n")
    assert ui.installed_state(home, rows) == expected
    (home / "config.yaml").unlink()
    assert ui.installed_state(home, rows) == expected


@pytest.mark.parametrize("tier", ["community", "verified", "official"])
def test_install_requires_review_and_separate_activation(home, entry, monkeypatch, tier):
    entry.tier = tier
    row = mp.public_row(entry)
    path = home / "plugins/.install-metadata.json"
    records = json.loads(path.read_text())
    records["fixture"]["catalog"]["tier"] = tier
    path.unlink()
    config = home / "config.yaml"
    config.write_text("plugins:\n  enabled: [radhouse]\n")
    cli, installer = Mock(), Mock()
    monkeypatch.setattr(mp, "catalog_entries", lambda _: {entry.name: entry})
    cli._get_enabled_set.return_value = {"radhouse"}
    cli._discover_all_plugins.return_value = []
    folder = home / "plugins/fixture"

    def install(candidate, **kwargs):
        assert candidate == entry and kwargs["inspected_sha"] == PIN
        assert kwargs["python_deps"] is False and kwargs["force"] is False
        for props in ({"name": "google"}, {"name": "fixture", "kind": "platform"},
                      {"name": "fixture", "capabilities": ["extra"]}):
            with pytest.raises(ValueError):
                kwargs["before_swap"](props, folder)
        kwargs["before_swap"]({"name": "fixture"}, folder)
        path.write_text(json.dumps(records))
        return folder, {}, "fixture"

    installer.install_catalog_entry.side_effect = install
    ui.apply_change(home, row, "install", mp, cli, installer)
    cli.cmd_enable.assert_not_called()
    with pytest.raises(ValueError):
        ui.apply_change(home, row, "install", mp, cli, installer)
    installer.install_catalog_entry.assert_called_once()
    assert ui.installed_state(home, [row]) == {"demo": "installed"}

    cli._catalog_installed_dir.return_value = folder
    cli._plugins_dir.return_value = folder.parent
    cli._find_plugin_entry.return_value = ("fixture", "", "", "git", folder, "fixture")
    cli._read_install_metadata.return_value = records
    cli._read_manifest.return_value = {"name": "fixture"}
    cli.cmd_enable.side_effect = lambda *a, **kw: config.write_text(
        "plugins:\n  enabled: [radhouse, fixture]\n")
    ui.apply_change(home, row, "enable", mp, cli, installer)
    cli.cmd_enable.assert_called_once_with("fixture", allow_tool_override=False)
    assert available_tools(home, [row], GRANT) == {"demo": ["fixture_lookup"]}
    with pytest.raises(ValueError):
        ui.apply_change(home, row, "disable", mp, cli, installer)  # No persisted change
    cli.cmd_disable.side_effect = lambda key: config.write_text(
        "plugins:\n  enabled: [radhouse]\n  disabled: [fixture]\n")
    ui.apply_change(home, row, "disable", mp, cli, installer)
    cli.cmd_disable.assert_called_with("fixture")
    assert available_tools(home, [row], GRANT) == {}


def test_wrong_catalog_and_extra_arguments_never_reach_installer(home, entry, monkeypatch):
    row = mp.public_row(entry)
    monkeypatch.setattr(mp, "catalog_entries", lambda _: {entry.name: entry})
    cli = Mock()
    with pytest.raises(ValueError):
        ui.apply_change(home, dict(row, tools=[]), "disable", mp, cli, Mock())
    cli.cmd_disable.assert_not_called()
    monkeypatch.setattr(ui, "BASE", home)
    monkeypatch.setenv("HERMES_HOME", str(home))
    (home / "marketplace.json").write_text(json.dumps([row]))
    monkeypatch.setattr(ui.sys, "stdin", Mock(isatty=lambda: False))
    for args in (["remove", "demo", PIN], ["install", "../demo", PIN],
                 ["enable", "demo", PIN, "--force"], ["disable", "demo", "b" * 40]):
        assert ui.main(args) == 2


def test_command_binds_snapshot_to_the_pinned_installer(home, entry, monkeypatch):
    row = mp.public_row(entry)
    path = home / "marketplace.json"
    path.write_text(json.dumps([row]))
    cli, installer, apply = Mock(), Mock(), Mock()
    monkeypatch.setattr(ui, "BASE", home)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(sys, "path", sys.path[:])
    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: False))
    monkeypatch.setitem(sys.modules, "hermes_cli", SimpleNamespace(
        plugins_cmd=cli, plugins_cmd_catalog=installer))
    run = Mock(return_value={"HERMES_ROOT": mp.HERMES_ROOT})
    monkeypatch.setattr(ui.runpy, "run_path", run)
    monkeypatch.setattr(ui, "apply_change", apply)
    args = ["disable", "demo", PIN]
    assert ui.main(args) == 0
    run.assert_called_once_with(str(home / "marketplace.py"))
    apply.assert_called_once_with(home, row, "disable",
                                  SimpleNamespace(HERMES_ROOT=mp.HERMES_ROOT), cli, installer)
    for rows in ([], [row, row]):
        path.write_text(json.dumps(rows))
        with pytest.raises(ValueError):
            ui.main(args)
    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: True))
    assert ui.main(args) == 2
    apply.assert_called_once()


def test_symlinked_profile_never_permits_management_or_grants(home, entry):
    target = home / "plugins"
    target.rename(home / "other")
    target.symlink_to(home / "other", target_is_directory=True)
    row = mp.public_row(entry)
    assert ui.installed_state(home, [row]) == {"demo": "blocked"}
    assert available_tools(home, [row], GRANT) == {}
