"""Raise new upstream capabilities for review alongside the inventory in docs/."""
import ast
import os
from pathlib import Path
import re

import pytest


def test_pinned_hermes_inventory():
    source = os.getenv("RADHOUSE_TEST_HERMES_SOURCE")
    if not source:
        pytest.skip("Requires pinned Hermes")
    root = Path(source)
    module = ast.parse((root / "tools/toolsets.py").read_text())
    values = {node.targets[0].id: node.value for node in module.body
              if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)}
    core = set(ast.literal_eval(values["_HERMES_CORE_TOOLS"]))
    sets = {key.value: value for key, value in zip(values["TOOLSETS"].keys, values["TOOLSETS"].values)}
    bundle = sets["hermes-api-server"].args[1]
    assert bundle.func.id == "_core_without"
    assert {k.arg: ast.literal_eval(k.value) for k in bundle.keywords} == {"kanban": False}
    excluded = {arg.value for arg in bundle.args} | {name for name in core if name.startswith("kanban_")}
    doc = (Path(__file__).parents[1] / "docs/hermes-coverage.md").read_text()
    def names(section):
        cells = re.findall(r"^\| ([^|]*)\|", doc.split("## " + section + "\n")[1].split("\n## ")[0], re.M)
        return set(re.findall(r"\x60(\w+)\x60", " ".join(cells)))
    assert names("API bundle") == core - excluded
    assert names("Outside the stock API bundle") == excluded
    assert (len(core), len(core - excluded)) == (41, 24)
    assert set(sets) == set("""
        web search x_search vision video image_gen video_gen computer_use terminal skills browser
        cronjob file tts todo memory context_engine session_search connections project bot_room
        desktop_ui onboarding catalog clarify code_execution delegation kanban discord discord_admin
        debugging safe coding hermes-acp hermes-api-server hermes-cli hermes-cron hermes-telegram
        hermes-discord hermes-whatsapp hermes-slack hermes-signal hermes-bluebubbles hermes-email
        hermes-mattermost hermes-matrix hermes-sms hermes-webhook hermes-gateway
    """.split())
    guide = root / "website/docs/user-guide/features"
    assert {p.stem for p in guide.glob("*.md")} == set("""
        acp api-server batch-processing bot-screen browser built-in-plugins code-execution
        codex-app-server-runtime computer-use context-files context-references credential-pools
        credential-vault cron curator delegation deliverable-mode document-extraction
        execution-on-this-computer extending-the-dashboard fallback-providers goals heartbeat
        honcho hooks image-generation kanban-multi-gateway kanban-tutorial kanban-worker-lanes
        kanban language-packs loops lsp mcp memory-providers memory mixture-of-agents overview
        personality pets plugin-catalog plugins provider-routing skills skins spotify
        subscription-proxy tool-gateway tool-search tools tts vision voice-mode wake-word
        web-dashboard web-search webapp-auth x-search
    """.split())
