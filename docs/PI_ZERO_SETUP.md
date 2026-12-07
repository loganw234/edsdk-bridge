# Raspberry Pi Zero 2 W Wireless Tether Node Guide

Turn one or more **Raspberry Pi Zero 2 W** boards into tiny, battery-powered (~35–50 MB RAM) Canon USB-to-LAN camera nodes, controlled together from the **Multi-Camera Studio Hub** (`edsdk-bridge hub`) on your laptop or desktop.

Why USB-tethered Pi nodes instead of Canon's built-in Wi-Fi CCAPI?
- **Rock-solid connectivity:** Your workstation stays on normal Wi-Fi/Ethernet (and Tailscale) while each Pi talks to its camera over reliable USB PTP/EDSDK.
- **Zero-bloat on 512 MB RAM:** Each Pi runs pure-stdlib `edsdk-bridge node` without `[imaging]` dependencies (`numpy`/`rawpy`/TIFF). Heavy 24 MP `.CR3` IR prep and astro calibration run off-device on the Hub.
- **Built-in multi-camera scaling:** Add 2, 3, or 4 Pi Zero 2 W nodes to a single Hub for synchronized shutter triggers, live-view grids, and SHA-256 verified pull-and-prune (so the Pi's microSD never fills up).

---

## 1. Hardware Checklist (per camera node)

- **Raspberry Pi Zero 2 W** (quad-core ARM64, 512 MB RAM, 2.4 GHz Wi-Fi)
- **microSD card** (32–128 GB, A1/A2 recommended for `.CR3` burst buffering)
- **Micro-USB OTG adapter / OTG-wired Micro-USB to USB-C cable** plugged into the Pi's **`USB` (inner DATA) port**
  - *Important:* Standard Micro-USB charging/data cables leave the OTG ID pin floating and will not enumerate USB cameras in Host mode. Use a dedicated **Micro-USB OTG adapter** + your normal USB-A-to-USB-C camera cable (or an explicitly OTG-wired Micro-USB-to-C cable).
- **5V 2.5A USB power** (wall brick or USB power bank) plugged into the Pi's **`PWR IN` (outer) port**
- *(Optional)* **Mini-HDMI** (not Micro-HDMI!) adapter for local console debugging

---

## 2. Flash 64-bit Raspberry Pi OS Lite (Headless)

Use **Raspberry Pi Imager**:

1. **Device:** Raspberry Pi Zero 2 W
2. **OS:** **Raspberry Pi OS Lite (64-bit)** *(Debian Bookworm/Trixie `aarch64` — required for Canon's official `ARM64/libEDSDK.so`)*
3. **Edit Settings (OS Customisation):**
   - **Hostname:** e.g. `pi-cam1` (use `pi-cam2`, `pi-cam3` for additional bodies)
   - **Username & Password:** e.g. `logan`
   - **Wireless LAN:** Your Wi-Fi SSID, password, and country code
   - **Services:** Enable SSH (password or public-key auth)
4. Flash the card, insert into the Pi Zero 2 W, apply power to **`PWR IN`**, wait ~60 seconds, and SSH in:
   ```bash
   ssh logan@pi-cam1.local
   ```

---

## 3. Install `edsdk-bridge` on the Pi

On the Pi:
```bash
git clone https://github.com/loganw234/edsdk-bridge.git ~/edsdk-bridge
cd ~/edsdk-bridge
chmod +x deploy/pi-zero/setup_pi_zero.sh
./deploy/pi-zero/setup_pi_zero.sh
```

This installs `libusb-1.0-0`, `python3-venv`, the Canon USB udev rule ([99-canon-edsdk.rules](../deploy/pi-zero/99-canon-edsdk.rules)), adds your user to `plugdev`, and creates a lean zero-dependency `.venv`.

Log out and back in (or `sudo reboot`) so the `plugdev` group applies.

---

## 4. Copy Canon's Official ARM64 `libEDSDK.so`

Extract `EDSDK/Library/ARM64/libEDSDK.so` from your own downloaded Canon Linux EDSDK archive (for example `EDSDK_v13.21.10_Linux.zip`) and copy it to the Pi's ignored `EDSDK/ARM64/` folder:

```bash
# Run on your workstation (macOS / Linux / Windows PowerShell):
ssh logan@pi-cam1.local "mkdir -p ~/edsdk-bridge/EDSDK/ARM64"
scp path/to/EDSDK/Library/ARM64/libEDSDK.so logan@pi-cam1.local:~/edsdk-bridge/EDSDK/ARM64/libEDSDK.so
```

Plug your Canon camera into the Pi's inner **`USB` (DATA)** port via the OTG adapter, turn the camera **ON**, and verify detection on the Pi:

```bash
lsusb | grep -i canon
EDSDK_PATH=~/edsdk-bridge/EDSDK/ARM64/libEDSDK.so ~/edsdk-bridge/.venv/bin/edsdk-bridge list --json
```

---

## 5. Run as a Background `systemd` Service

`setup_pi_zero.sh` pre-renders a personalized unit file at `/tmp/edsdk-node.service` (capped at `MemoryMax=256M`, with `--auto-connect` and LAN UDP discovery enabled).

*(Optional but recommended on shared Wi-Fi)* Set a shared Bearer token:
```bash
echo "EDSDK_NODE_TOKEN=change-me-to-a-long-secret" | sudo tee /etc/default/edsdk-node
sudo chmod 600 /etc/default/edsdk-node
```

Install and start the service:
```bash
sudo install -m 0644 /tmp/edsdk-node.service /etc/systemd/system/edsdk-node.service
sudo systemctl daemon-reload
sudo systemctl enable --now edsdk-node.service
journalctl -u edsdk-node.service -f
```

Your Pi now exposes:
- Thin node API + full single-camera Studio UI on `http://pi-cam1.local:8765/`
- Node health telemetry (`GET /api/node/info` — CPU temp, free microSD GB, camera model, active job)
- Automatic LAN discovery UDP beacon on port `48765`

---

## 6. Connect to the Multi-Camera Studio Hub

On your desktop/laptop (no Canon EDSDK binary required on the Hub machine unless you pass `--with-local`):

```bash
# Optional: install [imaging] on the Hub machine so off-device IR prep & FITS work
pip install -e ".[imaging]"

# Launch the Hub UI:
edsdk-bridge hub --open

# Or pre-register Pi nodes (and optionally include a locally USB-tethered camera):
edsdk-bridge hub \
  --node r8=http://pi-cam1.local:8765 \
  --node r100-ir=http://pi-cam2.local:8765 \
  --with-local --open
```

In the Hub UI (`http://127.0.0.1:8770/`):
1. Click **Discover LAN Nodes** to auto-detect Pi Zero 2 W nodes on the local network (or enter a Tailscale IP like `http://100.x.y.z:8765` manually).
2. Toggle **Start Live View** on any card to watch multiple cameras simultaneously.
3. Click **Full Studio ↗** on any card to open that camera's full exposure / focus-stack / astro-calibration / timelapse Studio UI proxied transparently through the Hub (even if the node requires a Bearer token).
4. Select cameras and click **Sync Shoot Selected** to trigger all selected bodies simultaneously via a barrier, pull `.CR3`/`.JPG` files to the Hub with SHA-256 verification, optionally prune them from each Pi's microSD card, and optionally run off-device IR RAW prep directly on the Hub.

---

## 7. Field / Remote Tips

- **Field Hotspot + Tailscale:** Set the Pi's Wi-Fi to your phone hotspot (or a pocket travel router like GL.iNet) and install Tailscale on both the Pi and your laptop. Add the Pi to the Hub by its Tailscale MagicDNS name (`http://pi-cam1:8765`) with `EDSDK_NODE_TOKEN` enabled.
- **Power Saving:** Keep Live View stopped between framing/focusing to save both camera battery and Pi Wi-Fi airtime; headless intervalometer / astro calibration / focus-stack jobs run directly on the Pi even if your laptop sleeps or disconnects.
- **SD Card Protection:** Enable **"Free Pi microSD after SHA-256 verify"** in the Hub during long sessions so the Pi only buffers one frame at a time while the Hub archives everything.
