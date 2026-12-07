#!/usr/bin/env bash
# Turnkey bootstrap script for a Raspberry Pi Zero 2 W (64-bit Raspberry Pi OS Lite)
# running `edsdk-bridge node` as a thin, low-RAM (~40 MB) Canon USB-to-LAN camera bridge.
#
# Usage:
#   chmod +x deploy/pi-zero/setup_pi_zero.sh
#   ./deploy/pi-zero/setup_pi_zero.sh
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CURRENT_USER="${SUDO_USER:-$(whoami)}"
CAPTURE_DIR="${HOME}/edsdk-captures"
EDSDK_SO="${REPO_DIR}/EDSDK/ARM64/libEDSDK.so"

echo "==> edsdk-bridge Pi Zero 2 W Node Setup"
echo "    Repo: ${REPO_DIR}"
echo "    User: ${CURRENT_USER}"
echo "    Arch: $(uname -m)"

if [[ "$(uname -m)" != "aarch64" ]]; then
  echo "WARNING: Expected 64-bit ARM64 (aarch64) OS for Canon ARM64/libEDSDK.so; detected $(uname -m)."
  echo "         You can still use ARM32/libEDSDK.so if on 32-bit OS, or flash 64-bit Raspberry Pi OS Lite."
fi

echo "==> Installing minimal OS prerequisites (libusb-1.0-0, python3-venv, git)..."
sudo apt-get update -y
sudo apt-get install -y --no-install-recommends libusb-1.0-0 python3-venv python3-pip git

echo "==> Installing Canon USB udev rule (vendor 04a9 -> group plugdev)..."
sudo install -m 0644 "${REPO_DIR}/deploy/pi-zero/99-canon-edsdk.rules" /etc/udev/rules.d/99-canon-edsdk.rules
sudo usermod -aG plugdev "${CURRENT_USER}"
sudo udevadm control --reload-rules
sudo udevadm trigger

echo "==> Creating lightweight zero-dependency Python venv (no [imaging] bloat on 512 MB Pi)..."
python3 -m venv "${REPO_DIR}/.venv"
"${REPO_DIR}/.venv/bin/pip" install --upgrade pip
"${REPO_DIR}/.venv/bin/pip" install -e "${REPO_DIR}"

mkdir -p "${CAPTURE_DIR}"

echo "==> Generating personalized systemd unit in /tmp/edsdk-node.service..."
sed \
  -e "s|User=logan|User=${CURRENT_USER}|g" \
  -e "s|/home/logan/edsdk-bridge|${REPO_DIR}|g" \
  -e "s|/home/logan/edsdk-captures|${CAPTURE_DIR}|g" \
  "${REPO_DIR}/deploy/pi-zero/edsdk-node.service" > /tmp/edsdk-node.service

if [[ -f "${EDSDK_SO}" ]]; then
  echo "==> Found Canon ARM64 SDK binary at ${EDSDK_SO}"
  file "${EDSDK_SO}" || true
else
  echo ""
  echo "NOTE: Canon's proprietary ARM64 libEDSDK.so is not yet copied to:"
  echo "      ${EDSDK_SO}"
  echo "      Copy EDSDK/Library/ARM64/libEDSDK.so from your official Canon Linux EDSDK archive there,"
  echo "      e.g. from your workstation:"
  echo "      scp libEDSDK.so ${CURRENT_USER}@$(hostname).local:${EDSDK_SO}"
fi

echo ""
echo "==> Setup complete! Next steps:"
echo "  1. Log out & back in once (or reboot) so the 'plugdev' USB group takes effect."
echo "  2. Verify camera detection over USB OTG:"
echo "       EDSDK_PATH=${EDSDK_SO} ${REPO_DIR}/.venv/bin/edsdk-bridge list --json"
echo "  3. Optional: protect node API with a shared Bearer token:"
echo "       echo 'EDSDK_NODE_TOKEN=choose-a-secret' | sudo tee /etc/default/edsdk-node"
echo "       sudo chmod 600 /etc/default/edsdk-node"
echo "  4. Enable auto-start on boot:"
echo "       sudo install -m 0644 /tmp/edsdk-node.service /etc/systemd/system/edsdk-node.service"
echo "       sudo systemctl daemon-reload"
echo "       sudo systemctl enable --now edsdk-node.service"
echo "       journalctl -u edsdk-node.service -f"
