# Multi-Camera Live Streaming & Program Switcher (Windows, macOS, Linux PCs & Pi Zero 2 W)

`edsdk-bridge` includes a **subscription-free, cross-platform multi-camera switcher and OBS/virtual-camera bridge** built directly on Canon's EDSDK Live View (`EdsDownloadEvfImage`) — the exact same underlying USB PTP Live View protocol used by Canon's paid *EOS Webcam Utility Pro*, except:

- **Mix any combination of hosts:** Connect **Windows PCs**, **macOS laptops**, **Linux desktops/servers**, and **Raspberry Pi Zero 2 W** nodes into one central **Multi-Camera Studio Hub** (`edsdk-bridge hub`).
- **Zero camera menu switching:** Works with your cameras in normal USB mode (including bodies without native UVC like the **EOS R100**, as well as **EOS R8** and **EOS R10**) with **simultaneous exposure, white balance, AF, and focus control**.
- **Single persistent OBS Program URL:** Add `http://<hub>:8770/hub/api/program/stream` once in OBS Studio and hot-cut live between cameras in the Hub UI without OBS dropping the stream.
- **Smart Bandwidth Mode (`PC_Small`):** Uses Canon's `kEdsEvfOutputDevice_PC_Small` (`0x08`) on standby preview nodes while keeping the active **ON AIR** camera on full `kEdsEvfOutputDevice_PC` (`0x02`), preserving Wi-Fi headroom for Pi Zero 2 W nodes.

---

## 1. Honest Video Protocol Limits (EDSDK vs. UVC vs. HDMI)

Based on direct header audit of **EDSDK v13.21.10**:

| Path | Native Resolution | Audio | Simultaneous Exposure/Focus Control | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **EDSDK Live View (`edsdk-bridge`)** | `PC` (`0x02`): ~960×640 (still) / ~1024×576 (movie)<br>`PC_Small` (`0x08`): ~480×320 / ~512×288 | No | **Yes** (full Studio control) | Same protocol as Canon *EOS Webcam Utility Pro* (which software-upscales to 1080p on the PC). Optional `?width=1920&height=1080&fit=cover` Hub scaling matches that workflow for free. |
| **Native USB UVC (R8 / R10 menu)** | True 1080p30 | Yes | No (mutually exclusive with EDSDK on USB) | Supported on newer bodies like R8/R10; not available on R100. |
| **Clean Micro-HDMI + Capture Dongle** | True 1080p30/60 or 4K | Yes | **Yes** (when paired with USB EDSDK) | Best option if you need un-upscaled 1080p60/4K + audio + remote control simultaneously. |

---

## 2. Running Nodes on Any Combination of Computers

Every machine with a Canon camera plugged in over USB runs `edsdk-bridge node`:

### Windows PC Node
```powershell
$env:EDSDK_PATH = "C:\path\to\EDSDK\Dll\EDSDK.dll"
edsdk-bridge node --name studio-win-r8 --camera 0 --port 8765 --auto-connect

# Multiple cameras on one Windows PC? Run one node per camera index on consecutive ports:
edsdk-bridge node --name studio-win-r10 --camera 1 --port 8766 --auto-connect
```

### macOS Node (Apple Silicon / Intel)
```bash
# Run from a logged-in macOS Terminal (Aqua GUI session)
EDSDK_PATH=~/path/to/EDSDK.framework/EDSDK \
  edsdk-bridge node --name macbook-r10 --camera 0 --port 8765 --auto-connect
```

### Linux PC / Server Node (`x86_64`) or Raspberry Pi Zero 2 W (`aarch64`)
```bash
EDSDK_PATH=~/edsdk-bridge/EDSDK/ARM64/libEDSDK.so \
  edsdk-bridge node --name pi-cam1 --camera 0 --port 8765 --auto-connect
```
*(For unattended Raspberry Pi Zero 2 W boot via `systemd`, see [PI_ZERO_SETUP.md](PI_ZERO_SETUP.md).)*

> **Security on shared Wi-Fi / Tailscale:** Pass `--token <secret>` (or set `EDSDK_NODE_TOKEN=<secret>`) on every node and enter the same token when adding the node to the Hub. The Hub injects `Authorization: Bearer` server-side for both Program streaming and proxied Studio access.

---

## 3. Running the Central Multi-Camera Hub

On your control workstation (install `edsdk-bridge[imaging]` on the Hub if you want optional 1080p 16:9 Hub-side upscaling and off-device IR/Astro RAW prep):

```bash
# Pure network Hub (aggregates Windows / macOS / Linux / Pi nodes — no local EDSDK needed):
edsdk-bridge hub --open

# Or include a camera plugged directly into the Hub PC alongside remote nodes:
edsdk-bridge hub \
  --with-local \
  --node pi-cam1=http://pi-cam1.local:8765 \
  --node macbook=http://192.168.0.76:8765 \
  --open
```

1. Click **Discover LAN Nodes** to auto-detect every `edsdk-bridge node` on the local network (Windows, macOS, Linux, and Pi Zero 2 W all broadcast the same pure-stdlib UDP beacon on port `48765`).
2. Click **Cut to Program** on any connected camera card to send it **ON AIR**.

---

## 4. Connecting to OBS Studio & Virtual Webcam (Zoom / Teams / Discord)

1. Copy the **Persistent OBS / Media Source URL** from the top of the Hub UI:
   - **Native raw MJPEG (zero Hub CPU transcode):** `http://127.0.0.1:8770/hub/api/program/stream?fps=25`
   - **1080p 16:9 Hub-scaled (requires `edsdk-bridge[imaging]`):** `http://127.0.0.1:8770/hub/api/program/stream?fps=25&width=1920&height=1080&fit=cover`
2. In **OBS Studio**:
   - Add a **Media Source** (or **Browser Source**).
   - For **Media Source**: uncheck **Local File**, paste the URL into **Input**, check **Use hardware decoding when available**, and click **OK**.
   - *(Tip: You can also add individual cameras directly in OBS as separate scenes using `http://127.0.0.1:8770/hub/node/<node_id>/api/liveview/stream?fps=25`.)*
3. For **Zoom / Microsoft Teams / Discord / Google Meet**: click **Start Virtual Camera** in OBS Studio and pick **OBS Virtual Camera** as your webcam — no Canon subscription or third-party kernel drivers required.
