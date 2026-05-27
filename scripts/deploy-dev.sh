#!/usr/bin/env bash
# Bluezard dev deploy — rsync source to a remote Pi and restart the service.
#
# Usage:
#   bash scripts/deploy-dev.sh [user@]host [--full]
#
# Options:
#   --full   Force a full pip reinstall (needed when Python files or deps change).
#            Default: copies static files only + restarts the service.
#
# Examples:
#   bash scripts/deploy-dev.sh pi@rpi-player.local
#   bash scripts/deploy-dev.sh pi@rpi-player.local --full

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET_HOST="${1:-}"
FULL=false

for arg in "$@"; do
  case $arg in
    --full) FULL=true ;;
  esac
done

if [[ -z "$TARGET_HOST" || "$TARGET_HOST" == --* ]]; then
  echo "Usage: bash scripts/deploy-dev.sh [user@]host [--full]" >&2
  exit 1
fi

# Determine remote home dir
REMOTE_HOME=$(ssh "$TARGET_HOST" "echo \$HOME")
REMOTE_REPO="$REMOTE_HOME/Bluezard"
VENV_SITE=$(ssh "$TARGET_HOST" "ls -d /opt/bluezard/venv/lib/python*/site-packages/bluezard/static" 2>/dev/null || true)

echo "→ Syncing source to $TARGET_HOST:$REMOTE_REPO …"
rsync -a --exclude='.git' --exclude='venv/' --exclude='.env' \
  "$REPO_DIR/" "$TARGET_HOST:$REMOTE_REPO/"

if $FULL; then
  echo "→ Full pip reinstall …"
  ssh "$TARGET_HOST" "sudo /opt/bluezard/venv/bin/pip install --quiet --force-reinstall $REMOTE_REPO"
else
  if [[ -n "$VENV_SITE" ]]; then
    echo "→ Copying static files …"
    ssh "$TARGET_HOST" "sudo cp -r $REMOTE_REPO/bluezard/static/. $VENV_SITE/"
    echo "→ Copying templates …"
    ssh "$TARGET_HOST" "sudo cp -r $REMOTE_REPO/bluezard/templates/. \$(dirname $VENV_SITE)/templates/"
    echo "→ Copying Python modules …"
    ssh "$TARGET_HOST" "sudo cp $REMOTE_REPO/bluezard/*.py \$(dirname $VENV_SITE)/"
  else
    echo "→ Cannot locate installed package, falling back to pip reinstall …"
    ssh "$TARGET_HOST" "sudo /opt/bluezard/venv/bin/pip install --quiet --force-reinstall $REMOTE_REPO"
  fi
fi

echo "→ Restarting bluezard …"
ssh "$TARGET_HOST" "sudo systemctl restart bluezard"
sleep 3
STATUS=$(ssh "$TARGET_HOST" "systemctl is-active bluezard")
if [[ "$STATUS" == "active" ]]; then
  echo "✓ bluezard is active on $TARGET_HOST"
else
  echo "✗ bluezard failed to start (status: $STATUS)" >&2
  ssh "$TARGET_HOST" "sudo journalctl -u bluezard -n 20 --no-pager" >&2
  exit 1
fi
