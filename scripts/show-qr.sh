#!/usr/bin/env bash
# Display the Bluezard web UI URL and QR code from the installed .env.
#
# Usage:
#   bash scripts/show-qr.sh
#   bash scripts/show-qr.sh --env /opt/bluezard/.env
#   bash scripts/show-qr.sh --host rpi-player.local

set -euo pipefail

ENV_FILE="/opt/bluezard/.env"
PUBLIC_HOST=""

usage() {
  cat <<'EOF'
Display the Bluezard web UI URL and QR code from the installed .env.

Usage:
  bash scripts/show-qr.sh
  bash scripts/show-qr.sh --env /opt/bluezard/.env
  bash scripts/show-qr.sh --host rpi-player.local
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env)
      ENV_FILE="${2:-}"
      shift 2
      ;;
    --host)
      PUBLIC_HOST="${2:-}"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

if [[ -z "$ENV_FILE" || ! -f "$ENV_FILE" ]]; then
  echo "Bluezard .env not found: ${ENV_FILE:-<empty>}" >&2
  echo "Use --env /path/to/.env if Bluezard is installed elsewhere." >&2
  exit 1
fi

if [[ -r "$ENV_FILE" ]]; then
  ENV_CONTENT="$(cat "$ENV_FILE")"
elif command -v sudo >/dev/null 2>&1; then
  ENV_CONTENT="$(sudo cat "$ENV_FILE")"
else
  echo "Bluezard .env is not readable: $ENV_FILE" >&2
  echo "Run this script with sudo or install sudo." >&2
  exit 1
fi

read_env() {
  local key="$1"
  local value
  value=$(printf '%s\n' "$ENV_CONTENT" | grep -E "^${key}=" | tail -n 1 | cut -d= -f2- || true)
  value="${value%\"}"
  value="${value#\"}"
  value="${value%\'}"
  value="${value#\'}"
  printf '%s' "$value"
}

HOST="$(read_env BLUEZARD_HOST)"
PORT="$(read_env BLUEZARD_PORT)"
TOKEN="$(read_env BLUEZARD_TOKEN)"

PORT="${PORT:-8088}"

if [[ -z "$PUBLIC_HOST" ]]; then
  if [[ -n "$HOST" && "$HOST" != "0.0.0.0" && "$HOST" != "127.0.0.1" && "$HOST" != "localhost" ]]; then
    PUBLIC_HOST="$HOST"
  else
    PUBLIC_HOST="$(hostname -I 2>/dev/null | awk '{print $1}')"
  fi
fi

if [[ -z "$PUBLIC_HOST" ]]; then
  PUBLIC_HOST="$(hostname -f 2>/dev/null || hostname)"
fi

URL="http://${PUBLIC_HOST}:${PORT}/"
if [[ -n "$TOKEN" ]]; then
  QUERY="$(python3 -c 'import sys, urllib.parse; print(urllib.parse.urlencode({"bluezard_token": sys.argv[1]}))' "$TOKEN")"
  URL="${URL}?${QUERY}"
fi

echo "Bluezard Web UI:"
echo "$URL"
echo

if ! command -v qrencode >/dev/null 2>&1; then
  echo "qrencode is not installed; install it to display a QR code." >&2
  exit 0
fi

qrencode -t ANSIUTF8 -m 2 "$URL"
