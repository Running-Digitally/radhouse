# syntax=docker/dockerfile:1
# Multi-arch (linux/amd64, linux/arm64) Dockerfile for Radhouse web, sidecar, egress proxy, and container-browser-v1.
ARG PYTHON_IMAGE=python:3.14-slim
ARG SELKIES_REPO=https://github.com/selkies-project/selkies
ARG SELKIES_COMMIT=1aefc6ab475603d02a59c4ddec8790cee4c8d992
ARG SELKIES_ARCHIVE_SHA256=43be86dff567a96a65b37c6a5146d29554092a07220d98aeea762b4582885288

# The bridge launches agent-browser locally, even when Chromium runs in a guest.
# Verify both transport and page-only source gates before compiling for the host.
FROM rust@sha256:114c7a4425406451c2866b6aafe69fe29b1b298832db1277d411ac73c82d04d6 AS native-client
WORKDIR /build
RUN command -v python3 || (apt-get update && apt-get install -y --no-install-recommends python3)
ADD --checksum=sha256:f95f730316f2849fd62f41b2153f06fc6b78c76636270f98495c7e773ef77274 \
    https://codeload.github.com/vercel-labs/agent-browser/tar.gz/39a74c70d7759d5a6de7a22c04570bb626bbd081 /tmp/agent-browser.tar.gz
COPY runtime/hermes/native-view-only.patch /checks/hermes/
COPY runtime/hermes/native-view-only/source-lock.json runtime/hermes/native-view-only/verify_source.py /checks/hermes/native-view-only/
COPY runtime/selkies/native-page-only.patch runtime/selkies/native-page-only-lock.json runtime/selkies/verify_native_variant.py /checks/selkies/
RUN <<'EOF'
set -eu
tar -xzf /tmp/agent-browser.tar.gz --strip-components=1
python3 /checks/hermes/native-view-only/verify_source.py .
git apply /checks/hermes/native-view-only.patch
python3 /checks/hermes/native-view-only/verify_source.py . --patched
python3 /checks/selkies/verify_native_variant.py .
git apply /checks/selkies/native-page-only.patch
python3 /checks/selkies/verify_native_variant.py . --patched
EOF

ENV RADHOUSE_NATIVE_PAGE_ONLY=1 CARGO_TARGET_DIR=/build-target
ARG TARGETARCH
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,id=radhouse-browser-${TARGETARCH},target=/build-target,sharing=locked \
    cargo build --locked --profile ci --jobs 2 --manifest-path cli/Cargo.toml && \
    install -m 0755 /build-target/ci/agent-browser /opt/agent-browser

# Build pinned Selkies Python package & patched selkies-web-core bundle without shipping Node/npm at runtime.
FROM ${PYTHON_IMAGE} AS selkies-builder

ARG SELKIES_REPO
ARG SELKIES_COMMIT
ARG SELKIES_ARCHIVE_SHA256

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LANG=C.UTF-8

RUN apt-get update && apt-get install --no-install-recommends -y \
    ca-certificates \
    curl \
    nodejs \
    npm \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY runtime/selkies/prepare.py /build/runtime/selkies/prepare.py
COPY runtime/selkies/web /build/runtime/selkies/web
COPY runtime/selkies/SELKIES-LICENSE.txt /build/runtime/selkies/SELKIES-LICENSE.txt

RUN <<'EOF'
set -euo pipefail
curl -fsSL "${SELKIES_REPO}/archive/${SELKIES_COMMIT}.tar.gz" -o /tmp/selkies.tar.gz
python - "${SELKIES_ARCHIVE_SHA256}" <<'PY'
import hashlib, pathlib, shutil, subprocess, sys, tarfile
sys.path.insert(0, "/build/runtime/selkies")
import prepare

archive = pathlib.Path("/tmp/selkies.tar.gz")
expected_sha = sys.argv[1]
actual_sha = hashlib.sha256(archive.read_bytes()).hexdigest()
if actual_sha != expected_sha:
    raise SystemExit(f"selkies_archive_sha256 mismatch: {actual_sha} != {expected_sha}")

upstream = pathlib.Path("/tmp/selkies-upstream")
upstream.mkdir(parents=True, exist_ok=True)
with tarfile.open(archive) as tar:
    tar.extractall(upstream, filter="data")
members = [p for p in upstream.iterdir() if p.is_dir()]
if len(members) != 1:
    raise SystemExit("unexpected_selkies_archive_layout")
source = members[0]

target = source / "addons/selkies-web-core/selkies-ws-core.js"
target.write_text(prepare.patch_stream_client(target.read_text(encoding="utf-8")), encoding="utf-8")

gestures = source / "addons/selkies-web-core/lib/clipboard-sync.js"
text = gestures.read_text(encoding="utf-8")
changes = (
    ("const awaitsPasteEvent = !isChromium && chord", "const awaitsPasteEvent = chord"),
    ("if (isChromium) ev.preventDefault();", "if (isChromium && !awaitsPasteEvent) ev.preventDefault();"),
    ("""        if (!isChromium) {
            window.addEventListener('keydown', onCopyKeydown, true);
            window.addEventListener('paste', onPaste, true);
        }""", """        window.addEventListener('keydown', onCopyKeydown, true);
        window.addEventListener('paste', onPaste, true);"""),
    ("""        if (!isChromium) {
            window.removeEventListener('keydown', onCopyKeydown, true);
            window.removeEventListener('paste', onPaste, true);
        }""", """        window.removeEventListener('keydown', onCopyKeydown, true);
        window.removeEventListener('paste', onPaste, true);"""),
)
for anchor, replacement in changes:
    if text.count(anchor) != 1:
        raise SystemExit("deliberate_clipboard_anchor_changed")
    text = text.replace(anchor, replacement)
gestures.write_text(text, encoding="utf-8")

core = source / "addons/selkies-web-core"
subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=core, check=True)
subprocess.run(["npm", "--ignore-scripts", "run", "build"], cwd=core, check=True)

web_out = pathlib.Path("/opt/selkies-web")
shutil.copytree(core / "dist", web_out)
here = pathlib.Path("/build/runtime/selkies")
shutil.copyfile(here / "web/stream-bridge.js", web_out / "bridge.js")
shutil.copyfile(here / "web/transport.js", web_out / "transport.js")
shutil.copyfile(here / "web/mobile-input.js", web_out / "mobile-input.js")
for name in ("hardware-keyboard.js", "touch-controls.js"):
    shutil.copyfile(core / "lib" / name, web_out / name)
shutil.copyfile(here / "SELKIES-LICENSE.txt", web_out / "SELKIES-LICENSE.txt")

index_html = web_out / "index.html"
html = index_html.read_text(encoding="utf-8")
if "<head>" not in html or "</head>" not in html:
    raise SystemExit("selkies_html_unqualified")
index_html.write_text(
    html.replace("<head>", "<head><script src=\"./transport.js\"></script>", 1)
        .replace("</head>", "<script type=\"module\" src=\"bridge.js\"></script></head>", 1),
    encoding="utf-8",
)

client_src = pathlib.Path("/opt/selkies-client-source")
shutil.copytree(core, client_src, ignore=shutil.ignore_patterns("node_modules", "dist"))
shutil.copyfile(source / "LICENSE", client_src / "LICENSE")

pkg_out = pathlib.Path("/opt/selkies-pkg")
pkg_out.mkdir(parents=True, exist_ok=True)
bundle = source / "src/selkies/selkies_web"
bundle.mkdir(exist_ok=True)
(bundle / "__init__.py").write_text("\"\"\"Radhouse serves the separately frozen core.\"\"\"\n", encoding="utf-8")
shutil.copytree(source / "src", pkg_out / "src")
for name in ("pyproject.toml", "README.md", "LICENSE"):
    shutil.copyfile(source / name, pkg_out / name)
PY
rm -rf /tmp/selkies.tar.gz /tmp/selkies-upstream
EOF


FROM ${PYTHON_IMAGE} AS radhouse-app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/home/radhouse \
    LANG=C.UTF-8

RUN groupadd --gid 1000 radhouse \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin radhouse

WORKDIR /app

COPY pyproject.toml LICENSE README.md ./
COPY src ./src
COPY runtime ./runtime
COPY scripts ./scripts

RUN python -m pip install --no-cache-dir . \
    && mkdir -p /state /state/sidecar /run/radhouse-sidecar /run/radhouse-secrets /run/radhouse-model /run/radhouse-control /run/radhouse-connections \
    && chown -R radhouse:radhouse /app /state /run/radhouse-sidecar /run/radhouse-secrets /run/radhouse-model /run/radhouse-control /run/radhouse-connections \
    && chmod 0700 /state /state/sidecar /run/radhouse-sidecar /run/radhouse-secrets /run/radhouse-model /run/radhouse-control /run/radhouse-connections

USER radhouse

EXPOSE 8090
CMD ["python", "-m", "radhouse.chat", "serve", "--host", "0.0.0.0", "--port", "8090"]


FROM radhouse-app AS radhouse-sidecar
COPY --from=native-client /opt/agent-browser /usr/local/bin/agent-browser
RUN agent-browser --version | grep -Fx 'agent-browser 0.38.2'
EXPOSE 8643
CMD ["python", "runtime/hermes/sidecar.py"]


# Tier 1 zero-KVM isolated browser container (container-browser-v1) for macOS Apple Silicon, Linux, and cheap VPS.
FROM radhouse-app AS radhouse-browser

ARG TARGETARCH
ARG RADHOUSE_INSTALL_NVIDIA=false

USER root

RUN mkdir -p /etc/chromium/policies/managed /etc/opt/chrome_for_testing/policies/managed /etc/opt/chrome/policies/managed
COPY runtime/selkies/radhouse-chromium-policy.json /etc/chromium/policies/managed/radhouse.json
COPY runtime/selkies/radhouse-chromium-policy.json /etc/opt/chrome_for_testing/policies/managed/radhouse.json
COPY runtime/selkies/radhouse-chromium-policy.json /etc/opt/chrome/policies/managed/radhouse.json

RUN apt-get update && apt-get install --no-install-recommends -y \
    chromium \
    xvfb \
    xauth \
    xclip \
    xdotool \
    fonts-liberation \
    libgbm1 \
    libegl1 \
    libxkbcommon0 \
    libxkbcommon-x11-0 \
    libnss3 \
    libatk1.0-0 \
    libatk-bridge2.0-0 \
    libatspi2.0-0 \
    libxcomposite1 \
    libxdamage1 \
    libxrandr2 \
    libasound2t64 \
    libcups2 \
    libdrm2 \
    libpulse0 \
    libwayland-server0 \
    libwayland-client0 \
    libva2 \
    libva-drm2 \
    libva-x11-2 \
    libxcursor1 \
    libxi6 \
    libxfixes3 \
    libxtst6 \
    && rm -rf /var/lib/apt/lists/* \
    && test -x /usr/lib/chromium/chromium \
    && mkdir -p /state/browser \
    && chmod 0444 \
        /etc/chromium/policies/managed/radhouse.json \
        /etc/opt/chrome_for_testing/policies/managed/radhouse.json \
        /etc/opt/chrome/policies/managed/radhouse.json \
    && chown -R radhouse:radhouse /state/browser \
    && chmod 0700 /state/browser

COPY --from=selkies-builder /opt/selkies-pkg /tmp/selkies-pkg
COPY --from=selkies-builder /opt/selkies-web /opt/selkies-web
COPY --from=selkies-builder /opt/selkies-client-source /opt/selkies-client-source
COPY runtime/selkies/SELKIES-LICENSE.txt /opt/selkies-web/SELKIES-LICENSE.txt
COPY runtime/selkies/requirements.txt /tmp/selkies-requirements.txt

RUN ARCH="${TARGETARCH:-$(dpkg --print-architecture)}" && \
    if [ "${ARCH}" = "arm64" ] || [ "${RADHOUSE_INSTALL_NVIDIA}" != "true" ]; then \
        grep -v -E '^nvidia-ml-py([=<>!~; ]|$)' /tmp/selkies-requirements.txt > /tmp/selkies-requirements-resolved.txt; \
    else \
        cp /tmp/selkies-requirements.txt /tmp/selkies-requirements-resolved.txt; \
    fi && \
    python -m pip install --no-cache-dir -r /tmp/selkies-requirements-resolved.txt && \
    python -m pip install --no-cache-dir --no-deps /tmp/selkies-pkg && \
    rm -rf /tmp/selkies-pkg /tmp/selkies-requirements.txt /tmp/selkies-requirements-resolved.txt && \
    chown -R radhouse:radhouse /opt/selkies-web /opt/selkies-client-source

USER radhouse

ENV RADHOUSE_BROWSER_MODE=container-browser-v1 \
    RADHOUSE_BROWSER_STATE=/state/browser \
    RADHOUSE_CHROMIUM_BIN=/usr/lib/chromium/chromium \
    RADHOUSE_SELKIES_WEB_ROOT=/opt/selkies-web

EXPOSE 8080
CMD ["python", "-P", "runtime/selkies/space_guest.py", \
     "--state", "/state/browser", \
     "--proxy", "http://radhouse-browser-egress:18082", \
     "--credential-file", "/run/radhouse-secrets/browser_service_token", \
     "--bind", "0.0.0.0", \
     "--port", "8080", \
     "--reconcile-on-boot"]
