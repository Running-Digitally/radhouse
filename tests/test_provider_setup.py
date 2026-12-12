"""Offline provider setup, credential boundaries and Google first-start behavior."""

import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

from runtime.hermes import bundle_google, providers
from scripts import providers as host


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    for key in providers._ROUTE_ENV.values():
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / "config.yaml"
    path.write_text("plugins: {enabled: [radhouse]}\n"
                    "agent: {disabled_toolsets: [browser]}\n"
                    "fallback_providers: [unused]\n"
                    "model: {provider: auto, default: old, context_length: 1000, api_mode: old}\n")
    path.chmod(0o600)
    return path


@pytest.mark.parametrize("name", providers.CONNECTIONS)
def test_atomic_provider_selection_and_auth_command(name, config):
    plan = providers.CONNECTIONS[name]
    assert providers.preflight(plan.provider, plan.model) is None
    command = providers.auth_command(plan.provider)
    assert command[:6] == ["hermes", "auth", "add", plan.provider, "--type", plan.auth]
    assert ("--no-browser" in command) == (plan.auth == "oauth")
    assert "--api-key" not in command and "--insecure" not in command
    result = providers.activate(plan.provider, plan.model)
    assert result == providers.status() == {"provider": plan.provider, "model": plan.model}
    cfg = yaml.safe_load(config.read_text())
    assert cfg["model"] == {"provider": plan.provider, "default": plan.model}
    assert cfg["plugins"]["enabled"] == ["radhouse"]
    assert cfg["agent"]["disabled_toolsets"] == ["browser"]
    assert cfg["fallback_providers"] == []
    assert stat.S_IMODE(config.stat().st_mode) == 0o600


@pytest.mark.parametrize(("provider", "model"), [
    ("unknown", "gpt-6"), ("openai-codex", "x/model"), ("openai-api", "--help"),
    ("openai-api", "gpt-6\nprovider: other"), ("gemini", "gemini-4@remote"),
    ("google-ai-ultra", "gemini-4-argon"), ("gemini", "https://proxy.test"),
    ("nous", "sk-secret"), ("openrouter", "openai/sk-secret"), ("openai-api", {}),
])
def test_selection_refuses_invalid_routes(config, provider, model):
    original = config.read_bytes()
    with pytest.raises(ValueError):
        providers.activate(provider, model)
    assert config.read_bytes() == original


def test_activation_failure_preserves_whole_config(config, monkeypatch):
    original = config.read_bytes()
    monkeypatch.setattr(os, "replace", MagicMock(side_effect=OSError("write failed")))
    with pytest.raises(OSError):
        providers.activate("openai-api", "gpt-6.2-sol")
    assert config.read_bytes() == original
    assert list(config.parent.iterdir()) == [config]


def test_provider_status_never_reads_secrets(config, capsys):
    config.write_text("model: {provider: openrouter, default: sk-private, api_key: hidden}\n"
                      "credentials: {access_token: hidden}\n")
    (config.parent / "auth.json").mkdir()
    assert providers.main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"provider": "openrouter", "model": None}
    config.write_text("model: {provider: custom-secret, default: secret}\n")
    assert providers.status() == {"provider": None, "model": None}
    with pytest.raises(ValueError):
        providers.preflight("unknown", "model")


def test_status_never_discloses_yaml_errors(config, capsys):
    config.write_text("model: [secret-fixture")
    assert providers.main(["status", "--json"]) == 1
    out, err = capsys.readouterr()
    assert not out and "secret-fixture" not in err


def test_setup_refuses_proxies_and_stale_routes_before_auth(config, monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://proxy.invalid")
    with pytest.raises(ValueError, match="custom_route"):
        providers.preflight("openai-api", "gpt-6.2-sol")
    monkeypatch.delenv("OPENAI_BASE_URL")
    config.write_text("model: {base_url: https://proxy.invalid}\n")
    with pytest.raises(ValueError, match="custom_route"):
        providers.preflight("openai-codex", "gpt-6.2-sol")
    config.write_text("auth: {codex_login_flow: browser}\n")
    with pytest.raises(ValueError, match="device_code"):
        providers.preflight("openai-codex", "gpt-6.2-sol")


def test_host_cli_uses_correct_compose_service(monkeypatch):
    run = MagicMock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(host.subprocess, "run", run)
    assert host.main(["connect", "chatgpt", "--model", "gpt-6-sol"]) == 0
    run.assert_called_once_with(
        ["docker", "compose", "exec", "hermes-v1", "python", "-I", "/opt/radhouse/providers.py",
         "connect", "chatgpt", "--model", "gpt-6-sol"], cwd=host.ROOT)
    assert host.main(["status", "--json"]) == 0
    assert "-T" in run.call_args.args[0]
    assert run.call_args.args[0][-2:] == ["status", "--json"]


def test_cli_does_not_activate_after_failed_signin(config, monkeypatch):
    monkeypatch.setattr(providers.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(providers.sys, "stdout", SimpleNamespace(isatty=lambda: True, write=lambda _: None))
    monkeypatch.setattr("builtins.input", lambda _: "y")
    monkeypatch.setattr(providers.subprocess, "run", MagicMock(return_value=SimpleNamespace(returncode=1)))
    original = config.read_bytes()
    with pytest.raises(ValueError, match="incomplete"):
        providers.connect("chatgpt")
    assert config.read_bytes() == original


@pytest.mark.parametrize("approved", [True, False])
def test_ultra_cancellation_can_exit_zero(monkeypatch, approved):
    import termios

    child = MagicMock()
    child.__enter__.return_value = child
    child.wait.return_value = 0
    child.stdout = ["Signed in to Google AI Ultra plan\n" if approved else "Login cancelled.\n"]
    monkeypatch.setattr(providers.subprocess, "Popen", MagicMock(return_value=child))
    monkeypatch.setattr(providers.sys, "stdin", SimpleNamespace(fileno=lambda: 42))
    monkeypatch.setattr(termios, "tcgetattr", lambda fd: [0, 0, 0, termios.ECHO])
    change = MagicMock()
    monkeypatch.setattr(termios, "tcsetattr", change)
    assert providers._google_login(["hermes"]) is approved
    assert change.call_args_list[0].args[2][3] == 0
    assert change.call_args_list[-1].args[2][3] == termios.ECHO


def test_google_bundle_preserves_installation_and_removal(tmp_path):
    source = tmp_path / "google"
    source.mkdir()
    (source / "plugin.yaml").write_text("name: google\nkind: model-provider\n")
    home = tmp_path / "home"
    home.mkdir()
    cfg = {"_default_plugins_installed": ["another"]}
    assert bundle_google.seed(home, cfg, source)
    target = home / "plugins/google/plugin.yaml"
    assert target.read_bytes() == (source / "plugin.yaml").read_bytes()
    assert cfg["_default_plugins_installed"] == ["another", "google"]
    target.write_text("owner revision")
    assert not bundle_google.seed(home, {}, source)
    assert target.read_text() == "owner revision"
    target.unlink()
    target.parent.rmdir()
    assert not bundle_google.seed(home, cfg, source)


@pytest.mark.parametrize("cfg", [
    {"plugins": {"disabled": ["google"]}},
    {"plugins": {"disabled": ["model-providers/google"]}},
    {"plugins": {"entries": {"google": {"enabled": False}}}},
    {"_left_core_installed": ["google"]},
    {"security": {"allow_lazy_installs": False}},
])
def test_google_bundle_honors_optouts(tmp_path, cfg):
    assert not bundle_google.seed(tmp_path, cfg, tmp_path / "absent")
    assert not (tmp_path / "plugins").exists()


def test_unreviewed_google_catalog_changes_stop_before_fetch(tmp_path, monkeypatch):
    path = tmp_path / "google.yaml"
    path.write_text("name: google\nrepo: https://example.invalid/other\nsha: changed\n")
    process = MagicMock()
    monkeypatch.setattr(bundle_google.subprocess, "check_output", process)
    with pytest.raises(ValueError, match="catalog pin"):
        bundle_google.stage(path, tmp_path / "output")
    process.assert_not_called()
