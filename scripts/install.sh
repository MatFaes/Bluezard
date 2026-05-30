#!/usr/bin/env bash
# Bluezard install script for Debian Bookworm / Raspberry Pi OS
# Run as root:  sudo bash scripts/install.sh

set -euo pipefail

INSTALL_DIR=/opt/bluezard
STATE_DIR=/var/lib/bluezard
SERVICE_USER=bluezard
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# ─── Colour helpers ────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'
info()    { echo -e "${GREEN}[+]${NC} $*"; }
warn()    { echo -e "${YELLOW}[!]${NC} $*"; }
error()   { echo -e "${RED}[✗]${NC} $*"; exit 1; }
section() { echo -e "\n${BOLD}${CYAN}══ $* ══${NC}"; }
ask()     { echo -e "${BOLD}${YELLOW}[?]${NC} $*"; }

install_runtime_files() {
  local stage
  stage=$(mktemp -d)

  mkdir -p "$stage/bluezard" "$stage/scripts" "$stage/systemd"
  rsync -a --delete --exclude='__pycache__' --exclude='*.pyc' \
    "${REPO_DIR}/bluezard/" "$stage/bluezard/"
  cp "${REPO_DIR}/pyproject.toml" \
     "${REPO_DIR}/README.md" \
     "${REPO_DIR}/LICENSE" \
     "${REPO_DIR}/.env.example" \
     "$stage/"
  cp "${REPO_DIR}/scripts/show-qr.sh" \
     "${REPO_DIR}/scripts/update.sh" \
     "${REPO_DIR}/scripts/uninstall.sh" \
     "${REPO_DIR}/scripts/bluealsa-install.sh" \
     "$stage/scripts/"
  cp "${REPO_DIR}/systemd/bluezard.service" "$stage/systemd/"

  rsync -a --delete --exclude='venv/' --exclude='.env' "$stage/" "$INSTALL_DIR/"
  rm -rf "$stage"
}

set_install_permissions() {
  chown -R root:root "$INSTALL_DIR"
  find "$INSTALL_DIR" -type d -exec chmod 755 {} +
  chmod -R go-w "$INSTALL_DIR"
}

# ─── Non-interactive flag ──────────────────────────────────────────────────
NONINTERACTIVE=false
SELECTED_HCI=""
SELECTED_CARD=""
SELECTED_HOST=""
for arg in "$@"; do
  case $arg in
    --non-interactive) NONINTERACTIVE=true ;;
    --hci=*)           SELECTED_HCI="${arg#--hci=}" ;;
    --card=*)          SELECTED_CARD="${arg#--card=}" ;;
    --host=*)          SELECTED_HOST="${arg#--host=}" ;;
  esac
done

# If stdin is not a terminal, force non-interactive
[[ -t 0 ]] || NONINTERACTIVE=true

# ─── Root check ────────────────────────────────────────────────────────────
[[ $EUID -eq 0 ]] || error "This script must be run as root (sudo bash $0)"

# ─── OS check ──────────────────────────────────────────────────────────────
section "System check"
OS_PRETTY=$(grep -oP '(?<=^PRETTY_NAME=").*(?=")' /etc/os-release 2>/dev/null || echo "unknown")
OS_CODENAME=$(grep -oP '(?<=^VERSION_CODENAME=).*' /etc/os-release 2>/dev/null || echo "unknown")
info "OS: ${BOLD}${OS_PRETTY}${NC} (${OS_CODENAME})"
if grep -qi "bookworm\|debian\|raspbian" /etc/os-release 2>/dev/null; then
  info "Supported OS detected."
else
  warn "Target OS not recognised — continuing anyway."
fi
python3 --version | grep -qE "3\.(1[1-9]|[2-9][0-9])" \
  || warn "Python 3.11+ recommended. Found: $(python3 --version 2>&1)"

# ─── System packages ───────────────────────────────────────────────────────
section "System packages"

is_installed() { dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q "install ok installed"; }

# Step 1 — check what's already installed (no network needed)
# Detect BlueALSA from installed packages first
BLUEALSA_PKG=""
for candidate in bluez-alsa-utils bluealsa; do
  if is_installed "$candidate"; then
    BLUEALSA_PKG="$candidate"
    break
  fi
done

BASE_PKGS=(bluetooth bluez python3 python3-venv python3-pip alsa-utils qrencode)
MISSING=()
for pkg in "${BASE_PKGS[@]}"; do
  is_installed "$pkg" || MISSING+=("$pkg")
done
[[ -n "$BLUEALSA_PKG" ]] || MISSING+=("__bluealsa__")  # placeholder

if [[ ${#MISSING[@]} -eq 0 ]]; then
  info "All system packages already installed — skipping apt."
else
  # Step 2 — something is missing: refresh cache and resolve BlueALSA package name
  info "Refreshing apt cache…"
  apt-get update -qq

  if [[ -z "$BLUEALSA_PKG" ]]; then
    # Resolve distro-dependent BlueALSA package name:
    #   Debian Bookworm official repos  → bluez-alsa-utils
    #   Raspberry Pi OS Bookworm        → bluealsa
    for candidate in bluez-alsa-utils bluealsa; do
      if apt-cache policy "$candidate" 2>/dev/null \
          | awk '/Candidate:/{print $2}' \
          | grep -qv '(none)'; then
        BLUEALSA_PKG="$candidate"
        break
      fi
    done

    if [[ -z "$BLUEALSA_PKG" ]]; then
      _sources=$(grep -rhE '^deb ' /etc/apt/sources.list /etc/apt/sources.list.d/ 2>/dev/null \
                 | sed 's/^/    /' || echo "    (unable to read sources)")
      _policy=$(for c in bluez-alsa-utils bluealsa; do
                  echo "  $c:"; apt-cache policy "$c" 2>/dev/null | grep -E 'Installed|Candidate' | sed 's/^/    /' || true
                done)
      error "BlueALSA not found in apt sources (tried: bluez-alsa-utils, bluealsa).

  OS       : ${OS_PRETTY} (${OS_CODENAME})
  Sources  :
$_sources
  Policy   :
$_policy

  Fix: ensure the Debian main repo is present in your sources, e.g.:
    deb http://deb.debian.org/debian ${OS_CODENAME} main contrib non-free
  Then re-run this script.
  Build from source: https://github.com/arkq/bluez-alsa"
    fi
  fi

  # Replace placeholder with resolved package name
  MISSING=("${MISSING[@]/__bluealsa__/$BLUEALSA_PKG}")

  info "Installing missing packages: ${MISSING[*]}"
  apt-get install -y --no-install-recommends "${MISSING[@]}"
  info "System packages installed."
fi

info "BlueALSA package: ${BOLD}${BLUEALSA_PKG}${NC}"

# ─── Detect Bluetooth adapters ─────────────────────────────────────────────
section "Bluetooth adapter detection"

declare -a HCI_LIST=()
declare -a HCI_ADDR=()

for dev in /sys/class/bluetooth/hci*; do
  [[ -d "$dev" ]] || continue
  hci=$(basename "$dev")
  addr=$(cat "$dev/address" 2>/dev/null || echo "unknown")
  name=""
  # Try to get a friendly name from rfkill or hciconfig if available
  if command -v hciconfig &>/dev/null; then
    name=$(hciconfig "$hci" 2>/dev/null | grep -oP "(?<=Name: ')([^']+)" || true)
  fi
  HCI_LIST+=("$hci")
  HCI_ADDR+=("$addr")
  echo -e "  Found: ${BOLD}$hci${NC}  ${CYAN}$addr${NC}  $name"
done

if [[ ${#HCI_LIST[@]} -eq 0 ]]; then
  warn "No Bluetooth adapter found. Ensure bluetooth.service is running."
  warn "Continuing installation — adapter will be detected at runtime."
  SELECTED_HCI="hci0"
elif [[ ${#HCI_LIST[@]} -eq 1 ]]; then
  SELECTED_HCI="${HCI_LIST[0]}"
  info "Auto-selected adapter: ${BOLD}${SELECTED_HCI}${NC} (${HCI_ADDR[0]})"
elif [[ -n "$SELECTED_HCI" ]]; then
  info "Using adapter from argument: ${BOLD}${SELECTED_HCI}${NC}"
elif $NONINTERACTIVE; then
  SELECTED_HCI="${HCI_LIST[0]}"
  warn "Non-interactive mode: auto-selected first adapter: ${SELECTED_HCI}"
else
  ask "Multiple adapters found. Select one:"
  for i in "${!HCI_LIST[@]}"; do
    echo -e "  [$((i+1))] ${BOLD}${HCI_LIST[$i]}${NC}  ${HCI_ADDR[$i]}"
  done
  while true; do
    read -rp "  Choice [1-${#HCI_LIST[@]}]: " choice
    if [[ "$choice" =~ ^[0-9]+$ ]] && (( choice >= 1 && choice <= ${#HCI_LIST[@]} )); then
      SELECTED_HCI="${HCI_LIST[$((choice-1))]}"
      break
    fi
    echo "  Invalid choice."
  done
  info "Selected adapter: ${BOLD}${SELECTED_HCI}${NC}"
fi

# ─── Detect ALSA cards ─────────────────────────────────────────────────────
section "ALSA card detection"

declare -a CARD_NUM=()
declare -a CARD_ID=()
declare -a CARD_NAME=()

while IFS= read -r line; do
  # Format: " 0 [Headphones     ]: bcm2835_headphon - bcm2835 Headphones"
  if [[ "$line" =~ ^[[:space:]]*([0-9]+)[[:space:]]+\[([^]]+)\].*-[[:space:]]+(.+)$ ]]; then
    num="${BASH_REMATCH[1]}"
    cid="${BASH_REMATCH[2]// /}"   # strip trailing spaces
    cname="${BASH_REMATCH[3]}"
    CARD_NUM+=("$num")
    CARD_ID+=("$cid")
    CARD_NAME+=("$cname")
    echo -e "  card ${BOLD}$num${NC}: [${CYAN}$cid${NC}]  $cname"
  fi
done < /proc/asound/cards 2>/dev/null || true

if [[ ${#CARD_NUM[@]} -eq 0 ]]; then
  warn "No ALSA cards found — will default to plughw:0,0."
  SELECTED_CARD="0"
elif [[ ${#CARD_NUM[@]} -eq 1 ]]; then
  SELECTED_CARD="${CARD_NUM[0]}"
  info "Only one ALSA card — auto-selected: card ${BOLD}${SELECTED_CARD}${NC} (${CARD_NAME[0]})"
elif [[ -n "$SELECTED_CARD" ]]; then
  info "Using card from argument: ${BOLD}${SELECTED_CARD}${NC}"
elif $NONINTERACTIVE; then
  # In non-interactive mode, prefer the last card (most likely to be the USB DAC)
  SELECTED_CARD="${CARD_NUM[-1]}"
  warn "Non-interactive mode: auto-selected last card: ${SELECTED_CARD} (${CARD_NAME[-1]})"
  warn "Edit BLUEZARD_DEFAULT_PCM in /opt/bluezard/.env if this is wrong."
else
  echo
  echo "  Which card should BlueALSA send audio to?"
  echo "  (On Raspberry Pi, the USB DAC is usually the last card listed)"
  echo
  for i in "${!CARD_NUM[@]}"; do
    echo -e "  [${CARD_NUM[$i]}] ${BOLD}${CARD_NAME[$i]}${NC}  [${CARD_ID[$i]}]"
  done
  echo
  while true; do
    read -rp "  Enter card number: " choice
    valid=false
    for n in "${CARD_NUM[@]}"; do
      [[ "$choice" == "$n" ]] && valid=true && break
    done
    $valid && break
    echo "  Invalid card number."
  done
  SELECTED_CARD="$choice"
  # Find name for confirmation
  for i in "${!CARD_NUM[@]}"; do
    if [[ "${CARD_NUM[$i]}" == "$SELECTED_CARD" ]]; then
      info "Selected card ${BOLD}${SELECTED_CARD}${NC}: ${CARD_NAME[$i]}"
      break
    fi
  done
fi

# Resolve stable card ID from the selected card number
# Using the ID (e.g. plughw:C20,0) avoids breakage when card numbers
# change between reboots (common with USB DACs).
SELECTED_CARD_ID=""
for i in "${!CARD_NUM[@]}"; do
  if [[ "${CARD_NUM[$i]}" == "$SELECTED_CARD" ]]; then
    SELECTED_CARD_ID="${CARD_ID[$i]}"
    break
  fi
done

if [[ -n "$SELECTED_CARD_ID" ]]; then
  PCM_DEVICE="plughw:${SELECTED_CARD_ID},0"
else
  # Fallback to number if ID not found (e.g. --card= with unknown number)
  PCM_DEVICE="plughw:${SELECTED_CARD},0"
fi
info "Audio output PCM: ${BOLD}${PCM_DEVICE}${NC}"

# ─── Network binding ───────────────────────────────────────────────────────
section "Network binding"

if [[ -n "$SELECTED_HOST" ]]; then
  info "Using host from argument: ${BOLD}${SELECTED_HOST}${NC}"
elif $NONINTERACTIVE; then
  SELECTED_HOST="127.0.0.1"
  info "Non-interactive mode: defaulting to localhost (${SELECTED_HOST})."
else
  PI_IP_PREVIEW=$(hostname -I 2>/dev/null | awk '{print $1}')
  echo
  echo "  [1] Localhost only  (127.0.0.1)      — safe, reachable only from this device"
  echo "  [2] All interfaces  (0.0.0.0)        — reachable on the network (${PI_IP_PREVIEW})"
  echo
  while true; do
    read -rp "  Choice [1/2, default 1]: " choice
    choice="${choice:-1}"
    case "$choice" in
      1) SELECTED_HOST="127.0.0.1"; break ;;
      2) SELECTED_HOST="0.0.0.0";   break ;;
      *) echo "  Invalid choice." ;;
    esac
  done
fi

REQUIRE_TOKEN=false
SELECTED_TOKEN=""
if [[ "$SELECTED_HOST" == "0.0.0.0" ]]; then
  REQUIRE_TOKEN=true
  if [[ -f "${INSTALL_DIR}/.env" ]]; then
    # Réinstall — token existant détecté
    _existing_token=$(grep -oP '(?<=^BLUEZARD_TOKEN=).+' "${INSTALL_DIR}/.env" || true)
    if [[ -n "$_existing_token" ]] && ! $NONINTERACTIVE; then
      echo
      echo "  An auth token already exists in .env."
      echo "  [1] Keep existing token  (default)"
      echo "  [2] Generate a new token"
      echo "  [3] Remove token         (no authentication)"
      echo
      while true; do
        read -rp "  Choice [1/2/3, default 1]: " tok_choice
        tok_choice="${tok_choice:-1}"
        case "$tok_choice" in
          1) SELECTED_TOKEN="$_existing_token"; info "Keeping existing token.";  break ;;
          2) SELECTED_TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
             info "New token generated."
             break ;;
          3) SELECTED_TOKEN=""; warn "Token removed — web UI will be accessible without authentication."; break ;;
          *) echo "  Invalid choice." ;;
        esac
      done
    else
      # Non-interactive or no existing token
      SELECTED_TOKEN="$_existing_token"
      [[ -n "$SELECTED_TOKEN" ]] \
        && info "Keeping existing auth token." \
        || warn "No token in existing .env — the web UI will be accessible without authentication."
    fi
  elif $NONINTERACTIVE; then
    SELECTED_TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
    warn "Non-interactive mode: generated auth token (see summary)."
  else
    echo
    echo "  The web UI will be reachable on the network."
    echo "  An auth token prevents unauthorised access."
    echo
    read -rp "  Generate an auth token? [Y/n] " gen_token
    if [[ "${gen_token,,}" != "n" ]]; then
      SELECTED_TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
      info "Token generated."
    else
      warn "No token — the web UI will be accessible without authentication."
    fi
  fi
fi
info "Web UI will bind to: ${BOLD}${SELECTED_HOST}:8088${NC}"

# ─── Summary / confirm ─────────────────────────────────────────────────────
section "Configuration summary"
echo -e "  Install directory : ${BOLD}${INSTALL_DIR}${NC}"
echo -e "  State directory   : ${BOLD}${STATE_DIR}${NC}"
echo -e "  Service user      : ${BOLD}${SERVICE_USER}${NC}"
echo -e "  Bluetooth adapter : ${BOLD}${SELECTED_HCI}${NC}"
echo -e "  Audio output PCM  : ${BOLD}${PCM_DEVICE}${NC}"
echo -e "  Web UI binding    : ${BOLD}${SELECTED_HOST}:8088${NC}"
if [[ -n "$SELECTED_TOKEN" ]]; then
  echo -e "  Auth token        : ${BOLD}${SELECTED_TOKEN}${NC}"
else
  echo -e "  Auth token        : ${YELLOW}none${NC}"
fi
echo

if ! $NONINTERACTIVE; then
  read -rp "  Proceed with installation? [Y/n] " confirm
  [[ "${confirm,,}" == "n" ]] && { echo "Aborted."; exit 0; }
fi

# ─── Service user ──────────────────────────────────────────────────────────
section "Service user"
if ! id -u "$SERVICE_USER" &>/dev/null; then
  useradd --system --no-create-home --shell /usr/sbin/nologin \
    --comment "Bluezard service account" "$SERVICE_USER"
  info "Created user '${SERVICE_USER}'."
else
  info "User '${SERVICE_USER}' already exists."
fi
usermod -aG bluetooth "$SERVICE_USER"
usermod -aG audio "$SERVICE_USER"
info "User '${SERVICE_USER}' added to bluetooth, audio groups."

# ─── Install directory ─────────────────────────────────────────────────────
section "Installing files"
mkdir -p "$INSTALL_DIR"
install_runtime_files
set_install_permissions
info "Files installed to ${INSTALL_DIR}."

mkdir -p "$STATE_DIR"
chown "${SERVICE_USER}:${SERVICE_USER}" "$STATE_DIR"
chmod 750 "$STATE_DIR"
info "Runtime state directory ready at ${STATE_DIR}."

# ─── Python virtualenv ─────────────────────────────────────────────────────
section "Python environment"
VENV="${INSTALL_DIR}/venv"

# Recreate the venv if pip is missing (incomplete or first-time creation)
if [[ ! -x "${VENV}/bin/pip" ]]; then
  python3 -m venv --clear "${VENV}" \
    || error "python3 -m venv failed — is python3-venv installed?"
fi

[[ -x "${VENV}/bin/pip" ]] || error "pip not found in venv after creation — check python3-venv / ensurepip."

"${VENV}/bin/pip" install "${INSTALL_DIR}"
info "Python virtualenv ready."

# ─── Environment file ──────────────────────────────────────────────────────
if [[ ! -f "${INSTALL_DIR}/.env" ]]; then
  cp "${INSTALL_DIR}/.env.example" "${INSTALL_DIR}/.env"
  sed -i "s|^BLUEZARD_BLUEZ_ADAPTER=.*|BLUEZARD_BLUEZ_ADAPTER=${SELECTED_HCI}|" "${INSTALL_DIR}/.env"
  sed -i "s|^BLUEZARD_HOST=.*|BLUEZARD_HOST=${SELECTED_HOST}|"                   "${INSTALL_DIR}/.env"
  sed -i "s|^BLUEZARD_REQUIRE_TOKEN=.*|BLUEZARD_REQUIRE_TOKEN=${REQUIRE_TOKEN}|" "${INSTALL_DIR}/.env"
  sed -i "s|^BLUEZARD_TOKEN=.*|BLUEZARD_TOKEN=${SELECTED_TOKEN}|"                "${INSTALL_DIR}/.env"
  sed -i "s|^BLUEZARD_DEFAULT_PCM=.*|BLUEZARD_DEFAULT_PCM=${PCM_DEVICE}|"        "${INSTALL_DIR}/.env"
  sed -i "s|^BLUEZARD_STATE_DIR=.*|BLUEZARD_STATE_DIR=${STATE_DIR}|"             "${INSTALL_DIR}/.env"
  chown root:"${SERVICE_USER}" "${INSTALL_DIR}/.env"
  chmod 640 "${INSTALL_DIR}/.env"
  info "Created ${INSTALL_DIR}/.env (adapter: ${SELECTED_HCI}, PCM: ${PCM_DEVICE})."
else
  if grep -q "^BLUEZARD_REQUIRE_TOKEN=" "${INSTALL_DIR}/.env"; then
    sed -i "s|^BLUEZARD_REQUIRE_TOKEN=.*|BLUEZARD_REQUIRE_TOKEN=${REQUIRE_TOKEN}|" "${INSTALL_DIR}/.env"
  else
    echo "BLUEZARD_REQUIRE_TOKEN=${REQUIRE_TOKEN}" >> "${INSTALL_DIR}/.env"
  fi
  # Update DEFAULT_PCM even on reinstall (hardware may have changed)
  if grep -q "^BLUEZARD_DEFAULT_PCM=" "${INSTALL_DIR}/.env"; then
    sed -i "s|^BLUEZARD_DEFAULT_PCM=.*|BLUEZARD_DEFAULT_PCM=${PCM_DEVICE}|" "${INSTALL_DIR}/.env"
  else
    echo "BLUEZARD_DEFAULT_PCM=${PCM_DEVICE}" >> "${INSTALL_DIR}/.env"
  fi
  if grep -q "^BLUEZARD_STATE_DIR=" "${INSTALL_DIR}/.env"; then
    sed -i "s|^BLUEZARD_STATE_DIR=.*|BLUEZARD_STATE_DIR=${STATE_DIR}|" "${INSTALL_DIR}/.env"
  else
    echo "BLUEZARD_STATE_DIR=${STATE_DIR}" >> "${INSTALL_DIR}/.env"
  fi
  chown root:"${SERVICE_USER}" "${INSTALL_DIR}/.env"
  chmod 640 "${INSTALL_DIR}/.env"
  info ".env already exists — updated DEFAULT_PCM to ${PCM_DEVICE}."
fi

# ─── Bluetooth device class ────────────────────────────────────────────────
section "Bluetooth configuration"

BT_CONF=/etc/bluetooth/main.conf
# Set device class to HiFi Audio Device (Audio/Video major, HiFi Audio minor).
# Prevents Android from showing a "connection problem" warning when connecting
# to a pure A2DP sink that doesn't expose HFP/HSP profiles.
if [[ ! -f "$BT_CONF" ]] || ! grep -q "^Class" "$BT_CONF"; then
  # Insert Class under [General], creating the section if needed
  if grep -q "^\[General\]" "$BT_CONF" 2>/dev/null; then
    sed -i '/^\[General\]/a Class = 0x240428' "$BT_CONF"
  else
    printf '[General]\nClass = 0x240428\n' | cat - "$BT_CONF" > /tmp/bt_main.conf \
      && mv /tmp/bt_main.conf "$BT_CONF"
  fi
  info "Bluetooth device class set to 0x240428 (HiFi Audio Device)."
else
  info "Bluetooth device class already configured — skipping."
fi

# ─── Systemd units ─────────────────────────────────────────────────────────
section "Systemd service units"

cp "${REPO_DIR}/systemd/bluezard.service" /etc/systemd/system/

# Bluezard manages bluealsa-aplay per-device — disable the static service
if systemctl is-enabled bluealsa-aplay.service &>/dev/null; then
  systemctl disable --now bluealsa-aplay.service 2>/dev/null || true
  info "Disabled static bluealsa-aplay.service (Bluezard manages players per-device)."
fi

# Allow the bluezard service user to restart bluealsa via polkit + D-Bus systemd.
# This avoids sudo and is compatible with NoNewPrivileges=yes in the service unit.
POLKIT_DIR=/etc/polkit-1/rules.d
mkdir -p "$POLKIT_DIR"
cat > "${POLKIT_DIR}/50-bluezard-bluealsa.rules" << 'POLKIT'
polkit.addRule(function(action, subject) {
  if (action.id === 'org.freedesktop.systemd1.manage-units' &&
      action.lookup('unit') === 'bluealsa.service' &&
      subject.user === 'bluezard') {
    return polkit.Result.YES;
  }
});
POLKIT
info "Polkit rule written: ${POLKIT_DIR}/50-bluezard-bluealsa.rules"

# Write initial codec env file if absent (bluealsa-install.sh may have set it already)
CODECS_ENV="${STATE_DIR}/bluealsa-codecs.env"
if [[ ! -f "$CODECS_ENV" ]]; then
  echo 'BLUEALSA_CODECS=-c SBC' > "$CODECS_ENV"
  info "Created ${CODECS_ENV} (SBC only — run scripts/bluealsa-install.sh for AAC/aptX)."
fi
chown "${SERVICE_USER}:${SERVICE_USER}" "$CODECS_ENV"
chmod 640 "$CODECS_ENV"

systemctl daemon-reload

# ─── Enable and start ──────────────────────────────────────────────────────
section "Enabling and starting services"
systemctl enable bluetooth.service
systemctl enable bluealsa.service
systemctl enable bluezard.service
info "Services enabled."

systemctl restart bluetooth.service \
  && info "bluetooth.service started." \
  || warn "bluetooth.service failed — check: journalctl -u bluetooth"

systemctl restart bluealsa.service \
  && info "bluealsa.service started." \
  || warn "bluealsa.service failed — check: journalctl -u bluealsa"

systemctl restart bluezard.service \
  && info "bluezard.service started." \
  || warn "bluezard.service failed — check: journalctl -u bluezard"

# ─── Final summary ─────────────────────────────────────────────────────────
PI_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
if [[ -n "$SELECTED_TOKEN" ]]; then
  WEB_URL="http://${PI_IP}:8088?bluezard_token=${SELECTED_TOKEN}"
else
  WEB_URL="http://${PI_IP}:8088"
fi

echo
echo -e "${BOLD}${GREEN}╔══════════════════════════════════════════════╗${NC}"
echo -e "${BOLD}${GREEN}║       Bluezard installation complete         ║${NC}"
echo -e "${BOLD}${GREEN}╚══════════════════════════════════════════════╝${NC}"
echo
echo -e "  Web UI   : ${BOLD}${WEB_URL}${NC}"
echo -e "  Config   : ${BOLD}${INSTALL_DIR}/.env${NC}"
echo -e "  State    : ${BOLD}${STATE_DIR}${NC}"
echo -e "  Logs     : ${BOLD}journalctl -fu bluezard${NC}"
echo -e "  Adapter  : ${BOLD}${SELECTED_HCI}${NC}"
echo -e "  PCM out  : ${BOLD}${PCM_DEVICE}${NC}"
echo
echo -e "  To pair: open the web UI → Main → + Add device"
echo -e "  To uninstall: ${BOLD}sudo bash ${INSTALL_DIR}/scripts/uninstall.sh${NC}"
echo

# QR code — scan with phone to open the web UI directly
if command -v qrencode &>/dev/null; then
  echo -e "${BOLD}  Scan to open on your phone:${NC}"
  echo
  qrencode -t ANSIUTF8 -m 2 "$WEB_URL"
  echo
fi
