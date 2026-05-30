#!/usr/bin/env bash
# Bluezard update script — pulls latest release from GitHub and redeploys
# Run as root:  sudo bash scripts/update.sh

set -euo pipefail

INSTALL_DIR=/opt/bluezard
STATE_DIR=/var/lib/bluezard
GITHUB_REPO="MatFaes/Bluezard"
GITHUB_URL="https://github.com/${GITHUB_REPO}.git"
TMP_DIR=$(mktemp -d)

# ─── Colour helpers ────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'
info()    { echo -e "${GREEN}[+]${NC} $*"; }
warn()    { echo -e "${YELLOW}[!]${NC} $*"; }
error()   { echo -e "${RED}[✗]${NC} $*"; exit 1; }
section() { echo -e "\n${BOLD}${CYAN}══ $* ══${NC}"; }

cleanup() { rm -rf "$TMP_DIR"; }
trap cleanup EXIT

deploy_runtime_files() {
  local source_dir=$1
  local target_dir=$2
  local stage
  stage=$(mktemp -d)

  mkdir -p "$stage/bluezard" "$stage/scripts" "$stage/systemd"
  rsync -a --delete --exclude='__pycache__' --exclude='*.pyc' \
    "$source_dir/bluezard/" "$stage/bluezard/"
  cp "$source_dir/pyproject.toml" \
     "$source_dir/README.md" \
     "$source_dir/LICENSE" \
     "$source_dir/.env.example" \
     "$stage/"
  cp "$source_dir/scripts/show-qr.sh" \
     "$source_dir/scripts/update.sh" \
     "$source_dir/scripts/uninstall.sh" \
     "$source_dir/scripts/bluealsa-install.sh" \
     "$stage/scripts/"
  cp "$source_dir/systemd/bluezard.service" "$stage/systemd/"

  rsync -a --delete --exclude='venv/' --exclude='.env' "$stage/" "$target_dir/"
  rm -rf "$stage"
}

set_install_permissions() {
  chown -R root:root "$INSTALL_DIR"
  find "$INSTALL_DIR" -type d -exec chmod 755 {} +
  chmod -R go-w "$INSTALL_DIR"
}

# ─── Root check ────────────────────────────────────────────────────────────
[[ $EUID -eq 0 ]] || error "Run as root: sudo bash $0"

# ─── Installed check ───────────────────────────────────────────────────────
[[ -d "$INSTALL_DIR" ]] \
  || error "Bluezard not found at ${INSTALL_DIR} — run install.sh first."
[[ -x "${INSTALL_DIR}/venv/bin/pip" ]] \
  || error "venv not found at ${INSTALL_DIR}/venv — run install.sh first."

# ─── Current version ───────────────────────────────────────────────────────
section "Current version"
CURRENT=$("${INSTALL_DIR}/venv/bin/python" -c \
  "from importlib.metadata import version; print(version('bluezard'))" 2>/dev/null || echo "unknown")
info "Installed : ${BOLD}${CURRENT}${NC}"

# ─── Fetch latest from GitHub ──────────────────────────────────────────────
section "Fetching latest code"
if ! command -v git &>/dev/null; then
  apt-get update -qq && apt-get install -y --no-install-recommends git
fi

info "Cloning ${GITHUB_REPO}…"
git clone --depth=1 --quiet "$GITHUB_URL" "$TMP_DIR/repo"

LATEST=$(python3 -c \
  "import tomllib
with open('$TMP_DIR/repo/pyproject.toml','rb') as f: d=tomllib.load(f)
print(d['project']['version'])" 2>/dev/null || echo "unknown")
info "Available : ${BOLD}${LATEST}${NC}"

if [[ "$CURRENT" == "$LATEST" && "$CURRENT" != "unknown" ]]; then
  warn "Already up to date (${CURRENT}). Use --force to reinstall anyway."
  [[ "${1:-}" == "--force" ]] || exit 0
fi

# ─── Stop service ──────────────────────────────────────────────────────────
section "Stopping service"
systemctl stop bluezard.service && info "bluezard stopped."

# ─── Deploy files ──────────────────────────────────────────────────────────
section "Deploying files"
deploy_runtime_files "$TMP_DIR/repo" "$INSTALL_DIR"
set_install_permissions
if [[ -f "${INSTALL_DIR}/.env" ]]; then
  chown root:bluezard "${INSTALL_DIR}/.env"
  chmod 640 "${INSTALL_DIR}/.env"
fi
mkdir -p "$STATE_DIR"
chown bluezard:bluezard "$STATE_DIR"
chmod 750 "$STATE_DIR"
CODECS_ENV="${STATE_DIR}/bluealsa-codecs.env"
if [[ -f "$CODECS_ENV" ]]; then
  chown bluezard:bluezard "$CODECS_ENV"
  chmod 640 "$CODECS_ENV"
fi
info "Files deployed."

# ─── Update systemd unit ───────────────────────────────────────────────────
section "Updating systemd unit"
cp "${INSTALL_DIR}/systemd/bluezard.service" /etc/systemd/system/
systemctl daemon-reload
info "bluezard.service updated."

# ─── Reinstall Python package ──────────────────────────────────────────────
section "Updating Python package"
"${INSTALL_DIR}/venv/bin/pip" install --quiet --force-reinstall "${INSTALL_DIR}"
info "Python package updated."

# ─── Restart service ───────────────────────────────────────────────────────
section "Starting service"
systemctl start bluezard.service \
  && info "bluezard started." \
  || error "bluezard failed to start — check: journalctl -u bluezard"

# ─── Summary ───────────────────────────────────────────────────────────────
echo
echo -e "${BOLD}${GREEN}╔══════════════════════════════════════════════╗${NC}"
echo -e "${BOLD}${GREEN}║         Bluezard updated successfully        ║${NC}"
echo -e "${BOLD}${GREEN}╚══════════════════════════════════════════════╝${NC}"
echo
echo -e "  ${CURRENT} → ${BOLD}${LATEST}${NC}"
echo -e "  Logs : ${BOLD}journalctl -fu bluezard${NC}"
echo
