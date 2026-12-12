"""Manage reviewed Hermes catalog plugins from the Radhouse operator's terminal.

The host process only passes arguments to Compose. The same file inside the
Hermes image uses the pinned installer behind `hermes plugins`. Owner web
requests use a separate, noninteractive adapter with additional checks.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys


IMAGE_SCRIPT = Path("/opt/radhouse/marketplace.py")
HERMES_ROOT = Path("/opt/hermes-agent")
CATALOG = HERMES_ROOT / "plugin-catalog"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
SHA = re.compile(r"[a-f0-9]{40}")
REPO = re.compile(r"https://(?:github\.com|gitlab\.com)/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+")
RESERVED = {"radhouse", "providers", "model-providers"}
PROTECTED_TOOLS = {"document_search", "document_read", "file_share"}


class Refused(ValueError):
    """Operator-facing refusal with no runtime credentials or configuration."""


def plugin_name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value) or value in RESERVED:
        raise Refused("Choose a catalog name. Local paths, URLs and reserved names are unavailable.")
    return value


def review_sha(value):
    if not SHA.fullmatch(value):
        raise Refused("Review the full 40-character commit in inspect and pass it with --sha.")
    return value


def catalog_entries(directory):
    # Only an argument to the pinned YAML reader. Never import code from a catalog tree.
    from hermes_cli import plugin_catalog

    removed = plugin_catalog.load_removed_list(directory)
    result = {}
    for entry in plugin_catalog.load_catalog(directory):
        if (not NAME.fullmatch(entry.name) or entry.name in RESERVED
                or not REPO.fullmatch(entry.repo) or not SHA.fullmatch(entry.sha)
                or any(part in {".", ".."} for part in entry.repo.split("/"))
                or plugin_catalog.match_removed(entry.name, removed)
                or plugin_catalog.match_removed(entry.repo, removed)):
            continue
        if entry.name in result:
            raise Refused("Ambiguous plugin catalog. Rebuild the pinned Hermes image.")
        result[entry.name] = entry
    if not result:
        raise Refused("No valid catalog found. Rebuild the pinned Hermes image.")
    return result


def public_row(entry):
    """Inert local data for the Settings catalog. No README, remote images or instructions."""
    caps = entry.capabilities
    description = " ".join(entry.description.split())
    return {
        "name": entry.name, "tier": entry.tier, "category": entry.category,
        "version": entry.version, "sha": entry.sha, "repo": entry.repo,
        "description": description[:699] + "…" if len(description) > 700 else description,
        "tools": caps.provides_tools, "hooks": caps.provides_hooks,
        "middleware": caps.provides_middleware, "requires_env": caps.requires_env,
    }


def export_catalog(directory, output):
    rows = [public_row(entry) for entry in catalog_entries(directory).values()]
    output.write_text(json.dumps(rows, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"Exported {len(rows)} Hermes plugin previews.")


def inspect_entry(entry):
    row = public_row(entry)
    row.update(description=entry.description, platforms=entry.platforms,
               requires_hermes=entry.requires_hermes, subdir=entry.subdir,
               default=entry.default, known_issues=entry.known_issues)
    # JSON quoting prevents terminal escapes in catalog-provided text.
    print(json.dumps(row, indent=2))
    print("Review the pinned source before installing. Enabled plugins can run code as Hermes.")
    if is_google(entry):
        print("Google is a default Hermes model provider and can activate on installation.")


def is_google(entry):
    return (entry.name == "google" and entry.tier == "official"
            and entry.repo == "https://github.com/NousResearch/hermes-official-plugins"
            and entry.subdir == "google")


def is_copilot(entry):
    return (entry.name == "github-copilot" and entry.tier == "community"
            and entry.repo == "https://github.com/NousResearch/hermes-labs-plugins"
            and entry.subdir == "github-copilot"
            and entry.sha == "f9fd3a3f3990369e7a8b01eccc7fd2eba9f10bc7")


def guard_manifest(entry, manifest):
    if not isinstance(manifest, dict) or not manifest:
        raise Refused("The plugin needs a readable manifest.")
    key = plugin_name(manifest.get("name") or entry.name)
    if str(manifest.get("kind", "")).strip().lower() == "model-provider" and not (is_google(entry) or is_copilot(entry)):
        raise Refused("Model providers can load immediately. Use the supported provider setup.")
    def declared(field):
        values = manifest.get(field) or []
        if not isinstance(values, list) or not all(isinstance(name, str) for name in values):
            raise Refused("The plugin declares unsupported capabilities.")
        return {name.strip() for name in values}

    tools = set(entry.capabilities.provides_tools) | declared("provides_tools")
    hooks = set(entry.capabilities.provides_hooks) | declared("provides_hooks")
    if ("tools.override" in declared("capabilities")
            or "pre_tool_call" in hooks or tools & PROTECTED_TOOLS
            or any(name.startswith("browser_") for name in tools)):
        raise Refused("This plugin overlaps Radhouse browser, file or tool controls.")
    return key


def install(entry, cli, installer, *, review=None):
    # Discovery during installation can include the temporary checkout itself.
    existing = {name for row in cli._discover_all_plugins() for name in (row[0], row[5])}

    def check_before_publish(manifest, tree):
        key = guard_manifest(entry, manifest)
        if key in existing or key in cli._get_enabled_set():
            raise Refused("A plugin or existing activation already uses this name.")
        if review is not None:
            review(manifest, tree)

    # Pass the reviewed catalog object, not a bare name which the live catalog
    # could resolve to a different repo or pin. Hermes checks recalls, host
    # compatibility and the scanned checkout before publishing the tree.
    target, _, _ = installer.install_catalog_entry(
        entry, force=False, python_deps=False, inspected_sha=entry.sha,
        before_swap=check_before_publish,
    )
    print(f"Installed {entry.name} as {target.name} at {entry.sha}.")
    if is_google(entry) or is_copilot(entry):
        print("This provider can load automatically. Check provider status before signing in.")
    else:
        print("Activation is separate. Review the plugin before running enable.")


def installed_target(cli, name):
    # Resolve the installer-owned catalog name first. A plugin directory and
    # its catalog identifier can differ. Never toggle a bundled name collision.
    target = cli._catalog_installed_dir(name)
    if target is None or target.parent != cli._plugins_dir() or target.is_symlink():
        raise Refused("No unique installed catalog plugin matched.")
    key = plugin_name(target.name)
    found = cli._find_plugin_entry(key)
    if (not found or found[3] not in {"user", "git"} or found[5] != key
            or found[0] in RESERVED or not found[4] or Path(found[4]) != target):
        raise Refused("The installed plugin identity does not match the selected catalog entry.")
    return target


def enable(entry, cli, installer):
    target = installed_target(cli, entry.name)
    record = cli._read_install_metadata().get(target.name, {})
    block = record.get("catalog") or {}
    if (record.get("allow_removed") or record.get("pinned") is not True
            or record.get("revision") != entry.sha or block.get("sha") != entry.sha
            or block.get("pin") != entry.sha or block.get("name") != entry.name
            or block.get("repo") != entry.repo or block.get("tier") != entry.tier):
        raise Refused("The recorded install differs from the reviewed catalog pin.")
    installer.raise_if_removed(entry.name, entry.repo, target.name)
    installer.refuse_incompatible_catalog_entry(entry)
    guard_manifest(entry, cli._read_manifest(target))
    # Let Hermes handle dependency and permission prompts, never auto-answer them.
    cli.cmd_enable(target.name, allow_tool_override=False)


def run_in_image(args):
    from hermes_cli import plugins_cmd as cli, plugins_cmd_catalog as installer

    if args.action == "list":
        cli.cmd_list(argparse.Namespace(plain=True))
        return
    if args.action == "disable":
        # Keep the off-switch available even for a recalled or outdated pin.
        cli.cmd_disable(installed_target(cli, args.name).name)
        return
    entries = catalog_entries(CATALOG)
    if args.action == "search":
        from hermes_cli.plugin_catalog import filter_entries
        matches = filter_entries(list(entries.values()), args.query)
        for item in matches[:args.limit]:
            print(f"{item.name:35} {item.tier:10} {item.category:12} {item.sha[:10]}")
        print(f"{len(matches)} matches. Use inspect NAME to review the full pin and disclosures.")
        return
    entry = entries.get(args.name)
    if entry is None:
        raise Refused("This plugin is absent from the image catalog.")
    if args.action == "inspect":
        inspect_entry(entry)
        return
    if args.sha != entry.sha:
        raise Refused("The reviewed SHA does not match the image catalog. Inspect the plugin again.")
    if args.action == "install":
        install(entry, cli, installer)
    elif args.action == "enable":
        enable(entry, cli, installer)


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    search = actions.add_parser("search", help="Search the pinned Hermes catalog")
    search.add_argument("query", nargs="?", default="")
    search.add_argument("--limit", type=int, default=30)
    actions.add_parser("list", help="Show Hermes plugin state and origin")
    for action in ("inspect", "install", "enable", "disable"):
        command = actions.add_parser(action, allow_abbrev=False)
        command.add_argument("name", type=plugin_name)
        if action in ("install", "enable"):
            command.add_argument("--sha", required=True, type=review_sha, help="Reviewed 40-character catalog SHA")
    args = parser.parse_args(argv)
    if args.action == "search" and not 1 <= args.limit <= 10000:
        parser.error("Use a result limit between 1 and 10000.")
    return args


def main(argv):
    if Path(__file__).resolve() == IMAGE_SCRIPT:
        sys.path.insert(0, str(HERMES_ROOT))
        if len(argv) == 3 and argv[0] == "export":
            export_catalog(Path(argv[1]), Path(argv[2]))
            return 0
        from hermes_cli.plugins_cmd import PluginOperationError
        try:
            run_in_image(arguments(argv))
        except PluginOperationError as exc:
            raise Refused(f"Hermes refused the change. {json.dumps(str(exc))}") from None
        return 0

    args = arguments(argv)
    interactive = args.action == "enable" and sys.stdin.isatty() and sys.stdout.isatty()
    command = ["docker", "compose", "exec", *([] if interactive else ["-T"]),
               "hermes-v1", "python", "-I", str(IMAGE_SCRIPT), *argv]
    return subprocess.run(command, cwd=Path(__file__).resolve().parents[1], check=False).returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (Refused, OSError) as exc:
        print(f"Marketplace unavailable. {exc}", file=sys.stderr)
        raise SystemExit(1) from None
