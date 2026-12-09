FROM python@sha256:9bed8554e926c07c6f908841d5ee88c33e8df9236b191526bbce81a9062ab43a
ARG TARGETARCH
ARG RADHOUSE_INSTALL_NVIDIA=false
RUN apt-get update && apt-get install --no-install-recommends -y \
    xvfb xauth xclip xdotool libgbm1 libegl1 libxkbcommon0 libxkbcommon-x11-0 \
    libnss3 libatk1.0-0 libatk-bridge2.0-0 libatspi2.0-0 libxcomposite1 \
    libxdamage1 libxrandr2 libasound2 libcups2 libdrm2 libpulse0 \
    libwayland-server0 libwayland-client0 libva2 libva-drm2 libva-x11-2 \
    libxcursor1 libxi6 libxfixes3 libxtst6 fonts-liberation \
    && rm -rf /var/lib/apt/lists/*
COPY selkies-src /build/src
COPY pyproject.toml README.md LICENSE /build/
COPY requirements.txt /build/requirements.txt
RUN ARCH="${TARGETARCH:-$(dpkg --print-architecture)}" && \
    if [ "${ARCH}" = "arm64" ] || [ "${RADHOUSE_INSTALL_NVIDIA}" != "true" ]; then \
        grep -v -E '^nvidia-ml-py([=<>!~; ]|$)' /build/requirements.txt > /build/requirements-resolved.txt; \
    else \
        cp /build/requirements.txt /build/requirements-resolved.txt; \
    fi && \
    python -m pip install --no-cache-dir -r /build/requirements-resolved.txt && \
    python -m pip install --no-cache-dir --no-deps /build && \
    python -c "import subprocess, sys; r = subprocess.run([sys.executable, '-m', 'pip', 'check'], capture_output=True, text=True); bad = [] if r.returncode == 0 else [l for l in (r.stdout + '\n' + r.stderr).splitlines() if l.strip() and 'nvidia-ml-py' not in l]; assert not bad, r.stdout + r.stderr" && \
    python -m pip freeze > /opt/python-dependencies.txt
COPY selkies-web /opt/selkies-web
COPY candidate/runtime/selkies/SELKIES-LICENSE.txt /opt/selkies-web/SELKIES-LICENSE.txt
COPY browser /opt/browser
COPY candidate /opt/candidate
COPY build-inputs.json /opt/build-inputs.json
COPY client-source /opt/selkies-client-source
RUN mkdir -p /etc/chromium/policies/managed /etc/opt/chrome_for_testing/policies/managed
COPY candidate/runtime/selkies/radhouse-chromium-policy.json /etc/chromium/policies/managed/radhouse.json
COPY candidate/runtime/selkies/radhouse-chromium-policy.json /etc/opt/chrome_for_testing/policies/managed/radhouse.json
RUN chmod 0444 /etc/chromium/policies/managed/radhouse.json /etc/opt/chrome_for_testing/policies/managed/radhouse.json
RUN useradd --uid 1000 --create-home radhouse && mkdir -p /state && chown radhouse:radhouse /state && chmod 0700 /state
USER radhouse
ENV RADHOUSE_BROWSER_MODE=fixture \
    RADHOUSE_CHROMIUM_BIN=/opt/browser/chrome-linux64/chrome \
    RADHOUSE_AGENT_BROWSER_BIN=/opt/browser/agent-browser \
    RADHOUSE_SELKIES_WEB_ROOT=/opt/selkies-web \
    RADHOUSE_BROWSER_STATE=/state \
    HOME=/home/radhouse \
    LANG=C.UTF-8
WORKDIR /opt/candidate
EXPOSE 8080
ENTRYPOINT ["python", "-P", "runtime/selkies/qualification.py"]
