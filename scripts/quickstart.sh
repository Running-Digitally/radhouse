#!/usr/bin/env bash
# Radhouse self-hosted quickstart
# Generates private 0600 .env atomically, initializes UID-1000 Docker named volumes
# (radhouse_secrets + radhouse_web_state) without passing secrets via CLI argv,
# validates docker-compose.yml, and prints your local URL & TOTP enrollment details.
set -euo pipefail
umask 077

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

FORCE=0
START_STACK=0
NO_TOTP=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --force) FORCE=1; shift ;;
    --up) START_STACK=1; shift ;;
    --no-totp) NO_TOTP=1; shift ;;
    -h|--help)
      cat <<'EOF'
Usage: ./scripts/quickstart.sh [--force] [--up] [--no-totp]

Options:
  --force    Regenerate .env and overwrite existing owner config in radhouse_web_state
  --up       Run `docker compose up -d --build` after bootstrap
  --no-totp  Disable TOTP requirement for local development only
EOF
      exit 0
      ;;
    *)
      echo "error: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if ! command -v docker >/dev/null 2>&1; then
  echo "error: docker is required (install Docker Desktop, OrbStack, Colima, or Docker Engine)" >&2
  exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
  echo "error: docker compose v2+ plugin is required" >&2
  exit 1
fi

gen_token() {
  if command -v python3 >/dev/null 2>&1; then
    python3 -c 'import secrets; print(secrets.token_urlsafe(36))'
  else
    openssl rand -base64 36 | tr '+/' '-_' | tr -d '=\n'
  fi
}

gen_fernet_key() {
  if command -v python3 >/dev/null 2>&1; then
    python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"))'
  else
    openssl rand 32 | openssl base64 -A | tr '+/' '-_'
  fi
}

ENV_TMP=""
cleanup() {
  if [[ -n "${ENV_TMP}" && -f "${ENV_TMP}" ]]; then
    rm -f "${ENV_TMP}"
  fi
}
trap cleanup EXIT

ENV_FILE="${ROOT_DIR}/.env"
if [[ -f "${ENV_FILE}" && "${FORCE}" -eq 0 ]]; then
  chmod 0600 "${ENV_FILE}"
  echo "Using existing ${ENV_FILE} (pass --force to regenerate)."
else
  WEB_BIND="${RADHOUSE_WEB_BIND:-127.0.0.1}"
  WEB_PORT="${RADHOUSE_WEB_PORT:-8090}"
  ORIGIN="${RADHOUSE_ORIGIN:-http://${WEB_BIND}:${WEB_PORT}}"
  OWNER_USER="${RADHOUSE_OWNER_USERNAME:-owner}"
  OWNER_ID="${RADHOUSE_OWNER_ID:-${OWNER_USER}}"
  HERMES_VER="${HERMES_VERSION:-v1.0.0}"
  BROWSER_SUBNET="${RADHOUSE_BROWSER_SUBNET:-172.30.0.0/24}"
  ENC_KEY="${RADHOUSE_AUTH_ENCRYPTION_KEY:-$(gen_fernet_key)}"
  HERMES_BEARER="${RADHOUSE_HERMES_BEARER:-$(gen_token)}"
  SIDECAR_BEARER="${RADHOUSE_SIDECAR_BEARER:-$(gen_token)}"
  BROWSER_TOKEN="${RADHOUSE_BROWSER_SERVICE_TOKEN:-$(gen_token)}"

  ENV_TMP="$(mktemp "${ROOT_DIR}/.env.tmp.XXXXXX")"
  chmod 0600 "${ENV_TMP}"
  cat > "${ENV_TMP}" <<EOF
RADHOUSE_WEB_BIND=${WEB_BIND}
RADHOUSE_WEB_PORT=${WEB_PORT}
RADHOUSE_ORIGIN=${ORIGIN}
RADHOUSE_OWNER_USERNAME=${OWNER_USER}
RADHOUSE_OWNER_ID=${OWNER_ID}
HERMES_VERSION=${HERMES_VER}
HERMES_MODEL=${HERMES_MODEL:-}
OPENROUTER_API_KEY=${OPENROUTER_API_KEY:-}
OPENAI_API_KEY=${OPENAI_API_KEY:-}
OPENAI_BASE_URL=${OPENAI_BASE_URL:-}
ANTHROPIC_API_KEY=${ANTHROPIC_API_KEY:-}
GEMINI_API_KEY=${GEMINI_API_KEY:-}
RADHOUSE_AUTH_ENCRYPTION_KEY=${ENC_KEY}
RADHOUSE_HERMES_BEARER=${HERMES_BEARER}
RADHOUSE_SIDECAR_BEARER=${SIDECAR_BEARER}
RADHOUSE_BROWSER_SERVICE_TOKEN=${BROWSER_TOKEN}
RADHOUSE_BROWSER_SUBNET=${BROWSER_SUBNET}
EOF
  mv -f "${ENV_TMP}" "${ENV_FILE}"
  ENV_TMP=""
  chmod 0600 "${ENV_FILE}"
  echo "Created private 0600 ${ENV_FILE}"
fi

# Load .env cleanly into the process environment (never passed on CLI argv)
set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a

if [[ -z "${RADHOUSE_OWNER_PASSWORD:-}" && -t 0 ]]; then
  read -r -s -p "Set Radhouse owner password (14+ chars): " RADHOUSE_OWNER_PASSWORD
  echo
  read -r -s -p "Confirm owner password: " RADHOUSE_OWNER_PASSWORD_CONFIRM
  echo
  if [[ "${RADHOUSE_OWNER_PASSWORD}" != "${RADHOUSE_OWNER_PASSWORD_CONFIRM}" ]]; then
    echo "error: passwords do not match" >&2
    exit 1
  fi
  export RADHOUSE_OWNER_PASSWORD
fi

# Non-secret CLI flags only; all secrets flow through environment variables / private volumes.
INIT_ARGS=(
  init-owner
  --state-dir /state
  --username "${RADHOUSE_OWNER_USERNAME:-owner}"
  --principal-id "${RADHOUSE_OWNER_ID:-${RADHOUSE_OWNER_USERNAME:-owner}}"
  --origin "${RADHOUSE_ORIGIN:-http://127.0.0.1:8090}"
  --hermes-endpoint "http://hermes-v1:8642"
  --sidecar-endpoint "http://radhouse-sidecar:8643"
)
if [[ -n "${RADHOUSE_ADDITIONAL_ORIGINS:-}" ]]; then
  IFS=',' read -r -a EXTRA_ORIGINS <<< "${RADHOUSE_ADDITIONAL_ORIGINS}"
  for extra in "${EXTRA_ORIGINS[@]}"; do
    if [[ -n "${extra}" ]]; then
      INIT_ARGS+=(--additional-origin "${extra}")
    fi
  done
fi
if [[ "${FORCE}" -eq 1 ]]; then
  INIT_ARGS+=(--force)
fi
if [[ "${NO_TOTP}" -eq 1 ]]; then
  INIT_ARGS+=(--no-totp)
fi

echo "Building radhouse-web image for UID-1000 volume bootstrap..."
docker compose build radhouse-web

echo "Initializing UID-1000 browser service token volume..."
docker compose run --rm --no-deps radhouse-init

HAS_CONFIG=0
if docker compose run --rm --no-deps --entrypoint python radhouse-web \
    -c 'import pathlib, sys; sys.exit(0 if pathlib.Path("/state/chat.json").exists() else 1)'; then
  HAS_CONFIG=1
fi

if [[ "${HAS_CONFIG}" -eq 0 || "${FORCE}" -eq 1 ]]; then
  # Pass secret env var names WITHOUT values so no secret ever enters process argv.
  ENV_PASS=(-e RADHOUSE_AUTH_ENCRYPTION_KEY -e RADHOUSE_HERMES_BEARER -e RADHOUSE_SIDECAR_BEARER)
  if [[ -n "${RADHOUSE_OWNER_PASSWORD:-}" ]]; then
    ENV_PASS+=(-e RADHOUSE_OWNER_PASSWORD)
  fi
  if [[ -n "${RADHOUSE_OWNER_TOTP_SECRET:-}" ]]; then
    ENV_PASS+=(-e RADHOUSE_OWNER_TOTP_SECRET)
  fi
  docker compose run --rm --no-deps \
    "${ENV_PASS[@]}" \
    radhouse-web python -m radhouse.chat "${INIT_ARGS[@]}"
else
  echo "Owner config already exists in radhouse_web_state (/state/chat.json); pass --force to rotate."
fi

echo "Validating Docker Compose configuration..."
docker compose config --quiet

if [[ -z "${OPENROUTER_API_KEY:-}${OPENAI_API_KEY:-}${ANTHROPIC_API_KEY:-}${GEMINI_API_KEY:-}" ]]; then
  echo
  echo "After signing in, open Settings to connect ChatGPT or bring your own API key."
  echo "For eligible Google AI Ultra accounts, run python3 scripts/providers.py connect google-ultra once Hermes starts."
fi

if [[ "${START_STACK}" -eq 1 ]]; then
  docker compose up -d --build
  echo
  echo "Radhouse is starting at: ${RADHOUSE_ORIGIN:-http://127.0.0.1:8090}"
else
  echo
  echo "Ready! Start your self-hosted Radhouse stack with:"
  echo "  docker compose up -d --build"
  echo "Then open: ${RADHOUSE_ORIGIN:-http://127.0.0.1:8090}"
fi
