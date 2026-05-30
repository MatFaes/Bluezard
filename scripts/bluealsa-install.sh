#!/usr/bin/env bash
# Build and install BlueALSA with AAC + aptX + aptX-HD codec support.
#
# Installs binaries to /usr/local/bin/ (does not overwrite the system package).
# Creates a systemd override so bluealsa.service uses the new binary.
#
# Usage:
#   sudo bash scripts/bluealsa-install.sh
#
# Options:
#   --source=DIR   Path to an existing bluez-alsa git checkout (skips clone)
#   --branch=NAME  Git branch/tag to check out (default: main)

set -euo pipefail

INSTALL_BIN=/usr/local/bin
STATE_DIR=/var/lib/bluezard
BLUEALSA_REPO="https://github.com/Arkq/bluez-alsa.git"
BLUEALSA_BRANCH="master"
BUILD_DIR=""

# ─── Colour helpers ────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'
info()    { echo -e "${GREEN}[+]${NC} $*"; }
warn()    { echo -e "${YELLOW}[!]${NC} $*"; }
error()   { echo -e "${RED}[✗]${NC} $*"; exit 1; }
section() { echo -e "\n${BOLD}${CYAN}══ $* ══${NC}"; }

# ─── Argument parsing ──────────────────────────────────────────────────────
for arg in "$@"; do
  case $arg in
    --source=*) BUILD_DIR="${arg#--source=}" ;;
    --branch=*) BLUEALSA_BRANCH="${arg#--branch=}" ;;
  esac
done

# ─── Root check ────────────────────────────────────────────────────────────
[[ $EUID -eq 0 ]] || error "This script must be run as root (sudo bash $0)"

# ─── Build dependencies ────────────────────────────────────────────────────
section "Build dependencies"

BUILD_DEPS=(
  git build-essential autoconf automake libtool pkg-config
  libbluetooth-dev libdbus-1-dev libglib2.0-dev libsbc-dev
  libfdk-aac-dev libopenaptx-dev
)

is_installed() { dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q "install ok installed"; }

MISSING=()
for pkg in "${BUILD_DEPS[@]}"; do
  is_installed "$pkg" || MISSING+=("$pkg")
done

if [[ ${#MISSING[@]} -gt 0 ]]; then
  info "Installing missing build deps: ${MISSING[*]}"
  apt-get update -qq
  apt-get install -y --no-install-recommends "${MISSING[@]}"
else
  info "All build dependencies already installed."
fi

# ─── Source ────────────────────────────────────────────────────────────────
section "BlueALSA source"

if [[ -n "$BUILD_DIR" ]]; then
  [[ -d "$BUILD_DIR" ]] || error "Source directory not found: $BUILD_DIR"
  info "Using existing source: ${BOLD}${BUILD_DIR}${NC}"
else
  BUILD_DIR=$(mktemp -d)
  trap 'rm -rf "$BUILD_DIR"' EXIT
  info "Cloning ${BLUEALSA_REPO} (branch: ${BLUEALSA_BRANCH}) …"
  git clone --depth=1 --branch "$BLUEALSA_BRANCH" "$BLUEALSA_REPO" "$BUILD_DIR"
fi

cd "$BUILD_DIR"
info "Source version: $(git describe --tags --always 2>/dev/null || echo 'unknown')"

# ─── Configure ────────────────────────────────────────────────────────────
section "Configure"

info "Running autoreconf …"
autoreconf --install --force 2>/dev/null

mkdir -p build && cd build

info "Configuring with AAC + aptX + aptX-HD …"
../configure \
  --enable-aac \
  --enable-aptx --with-libopenaptx \
  --enable-aptx-hd \
  2>&1 | grep -E 'fdk-aac|openaptx|aptx|ldac|error' || true

# Verify the codecs we care about were found
grep -q 'ENABLE_AAC 1'    config.h || error "AAC not enabled — is libfdk-aac-dev installed?"
grep -q 'ENABLE_APTX 1'   config.h || error "aptX not enabled — is libopenaptx-dev installed?"
grep -q 'ENABLE_APTX_HD 1' config.h || error "aptX-HD not enabled."

info "Configure OK — AAC, aptX, aptX-HD enabled."

# ─── Build ─────────────────────────────────────────────────────────────────
section "Build"

NPROC=$(nproc 2>/dev/null || echo 2)
info "Compiling with ${NPROC} jobs …"
make -j"$NPROC"

# ─── Install ───────────────────────────────────────────────────────────────
section "Install"

DAEMON_BIN="src/bluealsad"
APLAY_BIN="utils/aplay/bluealsa-aplay"

[[ -f "$DAEMON_BIN" ]] || error "Build failed — $DAEMON_BIN not found."
[[ -f "$APLAY_BIN"  ]] || error "Build failed — $APLAY_BIN not found."

cp "$DAEMON_BIN" "${INSTALL_BIN}/bluealsad"
cp "$APLAY_BIN"  "${INSTALL_BIN}/bluealsa-aplay"
chmod 755 "${INSTALL_BIN}/bluealsad" "${INSTALL_BIN}/bluealsa-aplay"

INSTALLED_VERSION=$("${INSTALL_BIN}/bluealsad" --version 2>&1 || echo "unknown")
info "Installed ${BOLD}${INSTALLED_VERSION}${NC} to ${INSTALL_BIN}/"

AVAILABLE_CODECS=$("${INSTALL_BIN}/bluealsad" --help 2>&1 \
  | grep -A3 'Available BT audio codecs' | grep 'a2dp-sink' || echo "unknown")
info "Available codecs: ${AVAILABLE_CODECS}"

# ─── Systemd override ──────────────────────────────────────────────────────
section "Systemd override"

OVERRIDE_DIR=/etc/systemd/system/bluealsa.service.d
mkdir -p "$OVERRIDE_DIR"
mkdir -p "$STATE_DIR"
if id -u bluezard &>/dev/null; then
  chown bluezard:bluezard "$STATE_DIR"
  chmod 750 "$STATE_DIR"
fi

CODECS_ENV="${STATE_DIR}/bluealsa-codecs.env"
if [[ ! -f "$CODECS_ENV" ]]; then
  echo 'BLUEALSA_CODECS=-c SBC -c AAC -c aptX -c aptX-HD' > "$CODECS_ENV"
fi
if id -u bluezard &>/dev/null; then
  chown bluezard:bluezard "$CODECS_ENV"
fi
chmod 640 "$CODECS_ENV"

cat > "${INSTALL_BIN}/bluealsad-bluezard" << 'EOF'
#!/usr/bin/env sh
set -eu

CODECS_ENV=/var/lib/bluezard/bluealsa-codecs.env
BLUEALSAD=/usr/local/bin/bluealsad

set -- -p a2dp-sink
found=0
expect_codec=0
tokens="-c SBC"

if [ -r "$CODECS_ENV" ]; then
  line=$(sed -n 's/^BLUEALSA_CODECS=//p' "$CODECS_ENV" | tail -n 1)
  if [ -n "$line" ]; then
    tokens=$line
  fi
fi

for token in $tokens; do
  if [ "$expect_codec" -eq 1 ]; then
    case "$token" in
      SBC|AAC|aptX|aptX-HD)
        set -- "$@" -c "$token"
        found=1
        ;;
    esac
    expect_codec=0
    continue
  fi
  if [ "$token" = "-c" ]; then
    expect_codec=1
  fi
done

if [ "$found" -eq 0 ]; then
  set -- "$@" -c SBC
fi

exec "$BLUEALSAD" "$@"
EOF
chmod 755 "${INSTALL_BIN}/bluealsad-bluezard"

cat > "${OVERRIDE_DIR}/codecs.conf" << 'EOF'
[Service]
ExecStart=
ExecStart=/usr/local/bin/bluealsad-bluezard
EOF

info "Codec config written to ${CODECS_ENV}"
info "Wrapper installed to ${INSTALL_BIN}/bluealsad-bluezard"
info "Systemd override written to ${OVERRIDE_DIR}/codecs.conf"

systemctl daemon-reload
systemctl restart bluealsa.service \
  && info "bluealsa.service restarted." \
  || warn "bluealsa.service restart failed — check: journalctl -u bluealsa"

sleep 1
ACTIVE_CODECS=$(busctl get-property org.bluealsa /org/bluealsa org.bluealsa.Manager1 Codecs 2>/dev/null || echo "unavailable")

# ─── Summary ───────────────────────────────────────────────────────────────
echo
echo -e "${BOLD}${GREEN}╔══════════════════════════════════════════════╗${NC}"
echo -e "${BOLD}${GREEN}║    BlueALSA codec build complete             ║${NC}"
echo -e "${BOLD}${GREEN}╚══════════════════════════════════════════════╝${NC}"
echo
echo -e "  Daemon     : ${BOLD}${INSTALL_BIN}/bluealsad${NC}  (${INSTALLED_VERSION})"
echo -e "  aplay      : ${BOLD}${INSTALL_BIN}/bluealsa-aplay${NC}"
echo -e "  Override   : ${BOLD}${OVERRIDE_DIR}/codecs.conf${NC}"
echo -e "  D-Bus      : ${BOLD}${ACTIVE_CODECS}${NC}"
echo
echo -e "  System package ${BOLD}/usr/bin/bluealsa${NC} is untouched."
echo -e "  Reconnect your devices — they will negotiate the best available codec."
echo
