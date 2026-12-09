# Multi-arch (linux/amd64, linux/arm64) Dockerfile for Radhouse web, sidecar, egress proxy, and container-browser-v1.
ARG PYTHON_IMAGE=python:3.14-slim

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
    && mkdir -p /state /state/sidecar /run/radhouse-sidecar /run/radhouse-secrets \
    && chown -R radhouse:radhouse /app /state /run/radhouse-sidecar /run/radhouse-secrets \
    && chmod 0700 /state /state/sidecar /run/radhouse-sidecar

USER radhouse

EXPOSE 8090
CMD ["python", "-m", "radhouse.chat", "serve", "--host", "0.0.0.0", "--port", "8090"]


# Tier 1 zero-KVM isolated browser container (container-browser-v1) for macOS Apple Silicon, Linux, and cheap VPS.
FROM radhouse-app AS radhouse-browser

USER root

RUN apt-get update && apt-get install --no-install-recommends -y \
    chromium \
    xvfb \
    xauth \
    xclip \
    xdotool \
    fonts-liberation \
    libgbm1 \
    libnss3 \
    libasound2 \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /etc/chromium/policies/managed /etc/opt/chrome/policies/managed /state/browser \
    && printf '%s\n' '{' \
        '  "PasswordManagerEnabled": false,' \
        '  "CredentialsEnableService": false,' \
        '  "PasswordLeakDetectionEnabled": false,' \
        '  "AutofillAddressEnabled": false,' \
        '  "AutofillCreditCardEnabled": false,' \
        '  "SyncDisabled": true' \
        '}' > /etc/chromium/policies/managed/radhouse.json \
    && cp /etc/chromium/policies/managed/radhouse.json /etc/opt/chrome/policies/managed/radhouse.json \
    && chmod 0444 /etc/chromium/policies/managed/radhouse.json /etc/opt/chrome/policies/managed/radhouse.json \
    && chown -R radhouse:radhouse /state/browser \
    && chmod 0700 /state/browser

USER radhouse

ENV RADHOUSE_BROWSER_MODE=container-browser-v1 \
    RADHOUSE_BROWSER_STATE=/state/browser \
    RADHOUSE_CHROMIUM_BIN=/usr/bin/chromium

EXPOSE 8080
CMD ["python", "-P", "runtime/selkies/space_guest.py", \
     "--state", "/state/browser", \
     "--proxy", "http://radhouse-browser-egress:18082", \
     "--credential-file", "/run/radhouse-secrets/browser_service_token", \
     "--bind", "0.0.0.0", \
     "--port", "8080"]
