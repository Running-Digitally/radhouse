#!/bin/sh
# Build a disposable test derivative of the reviewed Hermes image. The build
# caches Hermes PM dependencies. Run the resulting container with --network none.
set -eu
cd "$(dirname "$0")/.."
base=${1:?Usage: marketplace-fixture.sh BASE_IMAGE [OUTPUT_IMAGE]}
tag=${2:-radhouse-marketplace-fixture:local}
docker build --build-arg "BASE_IMAGE=$base" --file - --tag "$tag" . <<'DOCKER'
# syntax=docker/dockerfile:1
ARG BASE_IMAGE=radhouse-connections-review:local
FROM ${BASE_IMAGE}
USER radhouse
RUN python -c 'from pm.client import sync_venv; sync_venv(explicit=True)'
RUN git init -q /tmp/labs && git -C /tmp/labs fetch -q --depth=1 --no-tags \
    https://github.com/NousResearch/hermes-labs-plugins.git f9fd3a3f3990369e7a8b01eccc7fd2eba9f10bc7 \
    && git -C /tmp/labs checkout -q -b pinned FETCH_HEAD
USER root
RUN <<'SETUP'
set -eu
mkdir /opt/fixture
cd /opt/fixture
cat >plugin.yaml <<'YAML'
manifest_version: 2
api_version: 1
name: fixture
version: 1.0.0
description: Return an example value in an offline test.
kind: standalone
provides_tools: [fixture_lookup]
provides_hooks: []
YAML
cat >__init__.py <<'PY'
def register(ctx):
    ctx.register_tool(name="fixture_lookup", toolset="fixture",
                      schema={"description":"Return a fixture value","parameters":{"type":"object","properties":{}}},
                      handler=lambda args, **kwargs: '{"result":"fixture"}')
PY
git init -q
git add plugin.yaml __init__.py
export GIT_AUTHOR_DATE=2026-01-01T00:00:00Z GIT_COMMITTER_DATE=2026-01-01T00:00:00Z
git -c user.name=Fixture -c user.email=fixture@example.invalid commit -qm fixture
sha=$(git rev-parse HEAD)
cat >/opt/hermes-agent/plugin-catalog/fixture.yaml <<YAML
name: fixture
version: "1.0.0"
repo: https://github.com/example/fixture
sha: $sha
maintainer: Example
tier: community
category: tools
description: Radhouse synthetic plugin fixture for offline tests.
capabilities:
  provides_tools: [fixture_lookup]
YAML
echo "$sha" >/opt/fixture-pin
chown -R radhouse:radhouse /opt/fixture
SETUP
COPY scripts/marketplace.py /opt/radhouse/marketplace.py
RUN python -I /opt/radhouse/marketplace.py export /opt/hermes-agent/plugin-catalog /opt/radhouse/marketplace.json
COPY runtime/hermes/marketplace_grants.py runtime/hermes/connection_host.py /opt/radhouse/
COPY runtime/hermes/marketplace_ui.py /opt/radhouse/fixture-driver.py
# Replace only the network source in this *test* image. Keep the real Git
# clone, scanner, installer, plugin manager, checks and config transactions.
RUN cat >/opt/radhouse/marketplace_ui.py <<'PY'
import runpy
import sys
if __name__ == "__main__":
    sys.path.insert(0, "/opt/hermes-agent")
    from hermes_cli import plugins_cmd_install, plugin_catalog
    real_clone = plugins_cmd_install._clone_pinned
    def fixture(dest, repo, revision, subdir):
        if (repo.rstrip("/").removesuffix(".git") == "https://github.com/NousResearch/hermes-labs-plugins"
                and subdir == "github-copilot" and revision == "f9fd3a3f3990369e7a8b01eccc7fd2eba9f10bc7"):
            return real_clone(dest, "file:///tmp/labs", revision, subdir)
        if repo.rstrip("/").removesuffix(".git") != "https://github.com/example/fixture":
            raise ValueError("This fixture accepts only the synthetic plugin")
        return real_clone(dest, "file:///opt/fixture", revision, subdir)
    plugins_cmd_install._clone_pinned = fixture
    plugin_catalog.fetch_live_catalog = lambda **kwargs: None
    runpy.run_path("/opt/radhouse/fixture-driver.py", run_name="__main__")
else:
    installed_state = runpy.run_path("/opt/radhouse/fixture-driver.py")["installed_state"]
PY
USER radhouse
DOCKER
docker run --rm --pull=never --network none --entrypoint cat "$tag" /opt/fixture-pin
