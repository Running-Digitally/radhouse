"""Bundle Hermes v1.0.0's official default Google provider without a runtime download."""

import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory


SOURCE = Path(__file__).with_name("google")
PIN = "436d7be866a2fafa046a1c14e97ac1474bb7f767"
REPO = "https://github.com/NousResearch/hermes-official-plugins"
NAMES = {"google", "model-providers/google"}


def _catalog(path):
    from ruamel.yaml import YAML

    entry = YAML(typ="safe").load(path)
    expected = {"name": "google", "repo": REPO, "sha": PIN, "subdir": "google",
                "tier": "official", "maintainer": "NousResearch", "version": "1.0.0",
                "default": ">=1.0.0"}
    if not isinstance(entry, dict) or any(entry.get(k) != v for k, v in expected.items()):
        raise ValueError("Review the new Hermes Google catalog pin before building.")


def stage(catalog=Path("/opt/hermes-agent/plugin-catalog/google.yaml"), target=SOURCE):
    """Build only. No network access or code execution from the plugin at startup."""
    from ruamel.yaml import YAML

    _catalog(catalog)
    with TemporaryDirectory() as directory:
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=directory, text=True).strip()

        git("init", "--quiet")
        git("remote", "add", "origin", REPO + ".git")
        git("fetch", "--quiet", "--depth=1", "--no-tags", "--filter=blob:none", "origin", PIN)
        if git("rev-parse", "FETCH_HEAD") != PIN:
            raise ValueError("Unexpected Hermes Google provider revision.")
        git("checkout", "--quiet", "FETCH_HEAD", "--", "google")
        checkout = Path(directory) / "google"
        if any(p.is_symlink() for p in checkout.rglob("*")):
            raise ValueError("Unexpected symlink in Google provider.")
        manifest = YAML(typ="safe").load(checkout / "plugin.yaml")
        if (manifest.get("name") != "google" or manifest.get("kind") != "model-provider"
                or manifest.get("version") != "1.0.0" or not (checkout / "LICENSE").is_file()
                or not (checkout / "__init__.py").is_file()):
            raise ValueError("Unexpected Hermes Google provider package.")
        shutil.copytree(checkout, target)


def seed(home, cfg, source=SOURCE):
    """First start only. Hermes auto-discovers flat model-provider plugins.

    Its two install markers distinguish an empty profile from deliberate removal.
    An existing or disabled provider always wins over the image's copy.
    """
    plugins = cfg.get("plugins") or {}
    entries = plugins.get("entries") or {}
    for names in (plugins.get("disabled"), cfg.get("_default_plugins_installed"),
                  cfg.get("_left_core_installed")):
        if names is not None and (not isinstance(names, list) or NAMES.intersection(names)):
            return False
    if any((entries.get(name) or {}).get("enabled") is False for name in NAMES):
        return False
    if (cfg.get("security") or {}).get("allow_lazy_installs") is False:
        return False
    directory = home / "plugins"
    if directory.is_symlink() or any(os.path.lexists(directory / name) for name in NAMES):
        return False
    directory.mkdir(mode=0o700, exist_ok=True)
    with TemporaryDirectory(prefix=".google-", dir=directory) as temp:
        candidate = Path(temp) / "google"
        shutil.copytree(source, candidate)
        candidate.rename(directory / "google")
    cfg["_default_plugins_installed"] = [*(cfg.get("_default_plugins_installed") or []), "google"]
    return True


if __name__ == "__main__":
    stage()
