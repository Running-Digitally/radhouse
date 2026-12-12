"""Synthetic marketplace checks. Never read a real profile or launch Docker."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from runtime.hermes.marketplace_grants import available_tools
from scripts import marketplace as mp


PIN = "a" * 40
GRANT = f"demo@{PIN}:fixture_lookup"
REPO = "https://github.com/example/fixture"


@pytest.fixture
def entry():
    return NS(name="demo", repo=REPO, tier="community", category="tools", sha=PIN,
              description="A synthetic plugin", version="1.0.0", subdir="", default=False,
              platforms=[], requires_hermes=">=1.0", known_issues=[],
              capabilities=NS(provides_tools=["fixture_lookup", "fixture_history"],
                              provides_hooks=[], provides_middleware=[], requires_env=[]))


@pytest.fixture
def home(tmp_path):
    plugins = tmp_path / "plugins"
    folder = plugins / "fixture"
    folder.mkdir(parents=True)
    (tmp_path / "config.yaml").write_text("plugins:\n  enabled: [radhouse, fixture]\n")
    (folder / "plugin.yaml").write_text(
        "name: fixture\nprovides_tools: [fixture_lookup, fixture_history]\n")
    # Static checks must not import this module.
    (folder / "__init__.py").write_text("raise AssertionError('plugin executed')")
    (plugins / ".install-metadata.json").write_text(json.dumps({
        "fixture": {"pinned": True, "revision": PIN, "source": REPO,
                    "catalog": {"name": "demo", "repo": REPO, "pin": PIN,
                                "sha": PIN, "tier": "community"}}
    }))
    return tmp_path


def test_catalog_export_has_only_inert_fields(entry, monkeypatch, tmp_path, capsys):
    full = "x" * 750 + " required disclosure"
    entry.description = full
    entry.image = "https://assets.example.invalid/pixel"
    rows = [entry, NS(name="removed", repo=REPO, sha=PIN), NS(name="radhouse"),
            NS(name="other", repo="file:///tmp/test"), NS(name="-flag")]
    catalog = NS(load_catalog=lambda _: rows, load_removed_list=lambda _: ["removed"],
                 match_removed=lambda value, removed: value in removed)
    monkeypatch.setitem(sys.modules, "hermes_cli", NS(plugin_catalog=catalog))
    path = tmp_path / "marketplace.json"
    mp.export_catalog(tmp_path, path)
    row, = json.loads(path.read_text())
    assert set(row) == {"name", "repo", "sha", "description", "version", "tier", "category",
                        "tools", "hooks", "middleware", "requires_env"}
    assert row["tools"] == entry.capabilities.provides_tools and len(row["description"]) == 700
    mp.inspect_entry(entry)
    assert full in capsys.readouterr().out
    rows.append(entry)
    with pytest.raises(mp.Refused):
        mp.catalog_entries(tmp_path)


@pytest.mark.parametrize("argv", [
    ["disable", "radhouse"], ["enable", "providers", "--sha", PIN],
    ["install", "https://github.com/example/fixture", "--sha", PIN],
    ["install", "../demo", "--sha", PIN], ["install", "demo", "--sha", "main"],
    ["install", "demo", "--sha", PIN, "--force"], ["enable", "demo"],
    ["search", "--limit", "0"], ["export", "/tmp", "/tmp/unsafe"],
])
def test_host_refuses_non_catalog_arguments(argv, monkeypatch):
    run = Mock()
    monkeypatch.setattr(mp.subprocess, "run", run)
    with pytest.raises(SystemExit):
        mp.main(argv)
    run.assert_not_called()


def test_host_uses_compose_argv_and_returns_cli_status(monkeypatch):
    run = Mock(return_value=NS(returncode=19))
    monkeypatch.setattr(mp.subprocess, "run", run)
    args = ["search", "search phrase with spaces"]
    assert mp.main(args) == 19
    run.assert_called_once_with(
        ["docker", "compose", "exec", "-T", "hermes-v1", "python", "-I",
         "/opt/radhouse/marketplace.py", *args],
        cwd=Path(mp.__file__).resolve().parents[1], check=False)


def test_install_is_pinned_and_does_not_activate(entry, home):
    cli, installer = Mock(), Mock()
    cli._discover_all_plugins.return_value = []
    cli._get_enabled_set.return_value = {"radhouse"}
    installer.install_catalog_entry.return_value = (home / "plugins" / "fixture", {}, "fixture")
    mp.install(entry, cli, installer)
    call = installer.install_catalog_entry.call_args
    assert call.args == (entry,)
    assert call.kwargs["inspected_sha"] == PIN
    assert not call.kwargs["force"] and not call.kwargs["python_deps"]
    check = call.kwargs["before_swap"]
    check({"name": "fixture"}, home)
    with pytest.raises(mp.Refused):
        check({"name": "radhouse"}, home)
    cli.cmd_enable.assert_not_called()


@pytest.mark.parametrize("manifest", [
    {}, {"name": "model-providers"}, {"name": "example", "kind": "model-provider"},
    {"provides_tools": ["browser_type"]}, {"provides_tools": ["file_share"]},
    {"provides_hooks": ["pre_tool_call"]}, {"capabilities": [" tools.override"]},
])
def test_protects_admission_and_browser_tools(entry, manifest):
    with pytest.raises(mp.Refused):
        mp.guard_manifest(entry, manifest)


def test_official_google_provider_is_supported(entry):
    entry.name = entry.subdir = "google"
    entry.repo = "https://github.com/NousResearch/hermes-official-plugins"
    entry.tier = "official"
    assert mp.guard_manifest(entry, {"name": "google", "kind": "model-provider"}) == "google"


def test_enable_uses_authoritative_metadata_and_correct_alias(home, entry):
    cli, installer = Mock(), Mock()
    folder = home / "plugins" / "fixture"
    metadata = json.loads((folder.parent / ".install-metadata.json").read_text())
    cli._catalog_installed_dir.return_value = folder
    cli._plugins_dir.return_value = folder.parent
    cli._find_plugin_entry.return_value = ("fixture", "", "", "git", folder, "fixture")
    cli._read_install_metadata.return_value = metadata
    cli._read_manifest.return_value = {"name": "fixture"}
    mp.enable(entry, cli, installer)
    installer.raise_if_removed.assert_called_once_with("demo", REPO, "fixture")
    cli.cmd_enable.assert_called_once_with("fixture", allow_tool_override=False)
    metadata["fixture"]["catalog"]["pin"] = "b" * 40
    with pytest.raises(mp.Refused):
        mp.enable(entry, cli, installer)
    cli._find_plugin_entry.return_value = ("radhouse", "", "", "git", folder, "fixture")
    with pytest.raises(mp.Refused):
        mp.installed_target(cli, "demo")


def test_grant_intersection_with_catalog_manifest_and_configuration(home, entry):
    row = mp.public_row(entry)
    assert available_tools(home, [row], GRANT) == {"demo": ["fixture_lookup"]}
    assert available_tools(home, [row], GRANT + f",demo@{PIN}:fixture_history") == {
        "demo": ["fixture_history", "fixture_lookup"]}
    assert available_tools(home, [row, row], GRANT) == {}
    assert available_tools(home, [dict(row, tools=[])], GRANT) == {}
    assert available_tools(home, [dict(row, repo=REPO + "2")], GRANT) == {}
    (home / "plugins/fixture/plugin.yaml").write_text("name: fixture\nprovides_tools: [other]")
    assert available_tools(home, [row], GRANT) == {}


@pytest.mark.parametrize("grants", [
    "", "demo:fixture_lookup", f"demo@{'b'*40}:fixture_lookup", GRANT + ",incomplete",
    GRANT + "," + GRANT, f"demo@{PIN}:*", ",".join(f"demo@{PIN}:x{i}" for i in range(9)),
])
def test_grant_format_errors_deny_the_whole_set(home, entry, grants):
    assert available_tools(home, [mp.public_row(entry)], grants) == {}


@pytest.mark.parametrize("name", ["terminal", "read_file", "web_search", "browser_snapshot",
                                  "file_share", "mcp_login", "owner_terminal", "execute_code"])
def test_cannot_grant_native_names_even_if_declared(home, entry, name):
    entry.capabilities.provides_tools = [name]
    (home / "plugins/fixture/plugin.yaml").write_text(f"name: fixture\nprovides_tools: [{name}]")
    assert available_tools(home, [mp.public_row(entry)], f"demo@{PIN}:{name}") == {}


@pytest.mark.parametrize("config", [
    "enabled: [fixture]", "enabled: [radhouse]", "enabled: [radhouse, fixture]\n  disabled: [fixture]",
    "enabled: [radhouse, fixture]\n  entries: {fixture: {allow_tool_override: true}}",
    "enabled: [radhouse, fixture]\n  entries: {fixture: {granted_capabilities: [tools.override]}}",
    "enabled: [radhouse, fixture]\n  enabled: [radhouse, fixture]", "enabled: true", "[",
])
def test_grants_require_unambiguous_activation(home, entry, config):
    (home / "config.yaml").write_text("plugins:\n  " + config)
    assert available_tools(home, [mp.public_row(entry)], GRANT) == {}


def test_grants_ignore_forged_sidecar_and_reject_links(home, entry):
    folder = home / "plugins/fixture"
    path = folder / "plugin.yaml"
    path.rename(folder / "redirect")
    path.symlink_to("redirect")
    assert available_tools(home, [mp.public_row(entry)], GRANT) == {}
    path.unlink()
    os.mkfifo(path)
    assert available_tools(home, [mp.public_row(entry)], GRANT) == {}
    path.unlink()
    (folder / "redirect").rename(path)
    (folder.parent / ".install-metadata.json").rename(folder / ".hermes-catalog.json")
    assert available_tools(home, [mp.public_row(entry)], GRANT) == {}


@pytest.mark.parametrize("change", [
    {"revision": "b" * 40}, {"allow_removed": True}, {"pinned": False},
    {"catalog": {"name": "demo"}}, {"catalog": {"repo": REPO}},
])
def test_grants_require_exact_installer_provenance(home, entry, change):
    path = home / "plugins/.install-metadata.json"
    metadata = json.loads(path.read_text())
    metadata["fixture"].update(change)
    path.write_text(json.dumps(metadata))
    assert available_tools(home, [mp.public_row(entry)], GRANT) == {}


def test_grants_reject_ambiguous_records_and_overrides(home, entry):
    path = home / "plugins/.install-metadata.json"
    metadata = json.loads(path.read_text())
    path.write_text(json.dumps({**metadata, "other": metadata["fixture"]}))
    assert available_tools(home, [mp.public_row(entry)], GRANT) == {}
    path.write_text(json.dumps(metadata))
    manifest = home / "plugins/fixture/plugin.yaml"
    manifest.write_text(manifest.read_text() + "capabilities: [tools.override]\n")
    assert available_tools(home, [mp.public_row(entry)], GRANT) == {}
