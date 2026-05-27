#!/usr/bin/env bash
# Bluezard uninstall script
# Run as root:  sudo bash scripts/uninstall.sh

set -euo pipefail

INSTALL_DIR=/opt/bluezard
STATE_DIR=/var/lib/bluezard
SERVICE_USER=bluezard
SYSTEMD_DIR=/etc/systemd/system

BLUEZARD_SERVICES=(bluezard.service bluealsa-aplay.service)

# ─── Colour helpers ────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'
info()    { echo -e "${GREEN}[+]${NC} $*"; }
warn()    { echo -e "${YELLOW}[!]${NC} $*"; }
error()   { echo -e "${RED}[✗]${NC} $*"; exit 1; }
section() { echo -e "\n${BOLD}${CYAN}══ $* ══${NC}"; }
ask()     { echo -e "${BOLD}${YELLOW}[?]${NC} $*"; }

# ─── Non-interactive flag ──────────────────────────────────────────────────
NONINTERACTIVE=false
PURGE_PACKAGES=false
for arg in "$@"; do
  case $arg in
    --non-interactive) NONINTERACTIVE=true ;;
    --purge-packages)  PURGE_PACKAGES=true ;;
    -y|--yes)          NONINTERACTIVE=true ;;
  esac
done
[[ -t 0 ]] || NONINTERACTIVE=true

# ─── Root check ────────────────────────────────────────────────────────────
[[ $EUID -eq 0 ]] || error "This script must be run as root (sudo bash $0)"

# ─── Confirm ───────────────────────────────────────────────────────────────
echo
echo -e "${BOLD}${RED}Bluezard Uninstaller${NC}"
echo
echo "  This will remove:"
echo "    • Bluezard services (bluezard, bluealsa-aplay)"
echo "    • Install directory: ${INSTALL_DIR}"
echo "    • Runtime state directory: ${STATE_DIR}"
echo "    • Service user: ${SERVICE_USER}"
echo "    • Systemd unit files installed by Bluezard"
echo
echo "  This will NOT remove:"
echo "    • bluetooth.service / bluez"
echo "    • bluealsa.service"
echo "    • System Bluetooth configuration"
echo "    • Paired device data (/var/lib/bluetooth)"
echo

if ! $NONINTERACTIVE; then
  ask "Continue with uninstall? [y/N]"
  read -rp "  " confirm
  [[ "${confirm,,}" == "y" ]] || { echo "Aborted."; exit 0; }
fi

# ─── Stop and disable Bluezard services ───────────────────────────────────
section "Stopping Bluezard services"
for svc in "${BLUEZARD_SERVICES[@]}"; do
  if systemctl list-units --all --no-legend | grep -q "^[[:space:]]*${svc}"; then
    systemctl stop    "$svc" 2>/dev/null && info "Stopped  $svc" || warn "Could not stop $svc (may already be stopped)"
    systemctl disable "$svc" 2>/dev/null && info "Disabled $svc" || warn "Could not disable $svc"
  else
    warn "$svc is not installed — skipping."
  fi
done

# ─── Remove systemd unit files ─────────────────────────────────────────────
section "Removing systemd unit files"
for svc in "${BLUEZARD_SERVICES[@]}"; do
  unit="${SYSTEMD_DIR}/${svc}"
  if [[ -f "$unit" ]]; then
    rm -f "$unit"
    info "Removed $unit"
  fi
done
systemctl daemon-reload
info "systemd daemon reloaded."

# ─── Remove install directory ──────────────────────────────────────────────
section "Removing install directory"
if [[ -d "$INSTALL_DIR" ]]; then
  if ! $NONINTERACTIVE; then
    ask "Remove ${INSTALL_DIR} (includes .env and all Bluezard files)? [Y/n]"
    read -rp "  " confirm
    if [[ "${confirm,,}" == "n" ]]; then
      warn "Skipping removal of ${INSTALL_DIR}."
    else
      rm -rf "$INSTALL_DIR"
      info "Removed ${INSTALL_DIR}."
    fi
  else
    rm -rf "$INSTALL_DIR"
    info "Removed ${INSTALL_DIR}."
  fi
else
  info "${INSTALL_DIR} does not exist — skipping."
fi

# ─── Remove runtime state directory ─────────────────────────────────────────
section "Removing runtime state"
if [[ -d "$STATE_DIR" ]]; then
  if ! $NONINTERACTIVE; then
    ask "Remove ${STATE_DIR} (UI-managed settings)? [Y/n]"
    read -rp "  " confirm
    if [[ "${confirm,,}" == "n" ]]; then
      warn "Skipping removal of ${STATE_DIR}."
    else
      rm -rf "$STATE_DIR"
      info "Removed ${STATE_DIR}."
    fi
  else
    rm -rf "$STATE_DIR"
    info "Removed ${STATE_DIR}."
  fi
else
  info "${STATE_DIR} does not exist — skipping."
fi

# ─── Remove service user ───────────────────────────────────────────────────
section "Removing service user"
if id -u "$SERVICE_USER" &>/dev/null; then
  if ! $NONINTERACTIVE; then
    ask "Remove system user '${SERVICE_USER}'? [Y/n]"
    read -rp "  " confirm
    [[ "${confirm,,}" == "n" ]] && warn "Keeping user '${SERVICE_USER}'." || {
      userdel "$SERVICE_USER" 2>/dev/null && info "Removed user '${SERVICE_USER}'." \
        || warn "Could not remove user '${SERVICE_USER}' (may have active processes)."
    }
  else
    userdel "$SERVICE_USER" 2>/dev/null && info "Removed user '${SERVICE_USER}'." \
      || warn "Could not remove user '${SERVICE_USER}'."
  fi
else
  info "User '${SERVICE_USER}' does not exist — skipping."
fi

# ─── Optional: remove system packages ──────────────────────────────────────
if $PURGE_PACKAGES; then
  section "Removing system packages (--purge-packages)"
  warn "This will remove BlueALSA packages installed for Bluezard."
  warn "It will NOT remove bluetooth/bluez (shared with the system)."
  apt-get remove -y bluez-alsa-utils bluealsa 2>/dev/null \
    && info "Packages removed." || warn "Package removal failed — remove manually if needed."
elif ! $NONINTERACTIVE; then
  echo
  ask "Remove BlueALSA packages? (bluetooth/bluez are kept) [y/N]"
  read -rp "  " confirm
  if [[ "${confirm,,}" == "y" ]]; then
    apt-get remove -y bluez-alsa-utils bluealsa 2>/dev/null \
      && info "Packages removed." || warn "Package removal failed."
  else
    info "System packages kept."
  fi
fi

# ─── Done ──────────────────────────────────────────────────────────────────
echo
echo -e "${BOLD}${GREEN}Bluezard has been uninstalled.${NC}"
echo
echo "  Bluetooth pairing data is preserved in /var/lib/bluetooth."
echo "  bluetooth.service and bluealsa.service are still running."
echo
