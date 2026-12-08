"""Command-line interface for edsdk-bridge (`edsdk-bridge` / `python -m edsdk_bridge.cli`).

Every command supports `--json` for deterministic scripting and AI-agent integration.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any

from edsdk_bridge.agent import ToolRegistry
from edsdk_bridge.camera import CameraManager
from edsdk_bridge.errors import BridgeError
from edsdk_bridge.imaging import (
    IR_PRESETS,
    batch_prep_ir_folder,
    imaging_status,
    prep_ir_raw,
    raw_to_fits_16bit,
)
from edsdk_bridge.remote import (
    DEFAULT_BEACON_PORT,
    NodeBeaconBroadcaster,
    create_hub_server,
)
from edsdk_bridge.testing import (
    FakeEdSdkLibrary,
    make_r8_profile,
    make_r10_profile,
    make_r100_ir_mod_profile,
)
from edsdk_bridge.web import create_web_server


def _make_manager(args: argparse.Namespace) -> CameraManager:
    fake_profile = getattr(args, "fake_profile", None)
    if fake_profile:
        mapping = {
            "r8": [make_r8_profile()],
            "r10": [make_r10_profile()],
            "r100": [make_r100_ir_mod_profile()],
            "all": [make_r8_profile(), make_r10_profile(), make_r100_ir_mod_profile()],
        }
        return CameraManager.from_fake(FakeEdSdkLibrary(mapping[fake_profile]))
    return CameraManager.from_library(args.dll)


def _emit(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2))
        return
    print(json.dumps(payload, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="edsdk-bridge",
        description="Cross-platform Canon EDSDK command-line and agent interface.",
    )
    parser.add_argument(
        "--dll",
        help="Path to local Canon EDSDK.dll / libEDSDK.so / EDSDK.framework/EDSDK (defaults to EDSDK_PATH).",
    )
    parser.add_argument(
        "--fake-profile",
        choices=["r8", "r10", "r100", "all"],
        help="Use offline FakeEdSdkLibrary profile instead of native Canon hardware.",
    )
    parser.add_argument("--camera", type=int, default=0, help="Zero-based camera index (default: 0).")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List detected Canon cameras.")
    sub.add_parser("inspect", help="Print full camera info, exposure, live capabilities, and Focus Shift support.")
    sub.add_parser("capabilities", help="Print live PropertyDesc allowed values for exposure settings.")
    sub.add_parser("get", help="Read current exposure settings.")
    sub.add_parser("card-list", help="List files on all memory card volumes.")

    p_tools = sub.add_parser("tools", help="Print declarative AI-agent ToolRegistry JSON schemas.")
    p_tools.add_argument("--read-only", action="store_true", help="Include only read-only tools.")

    p_set = sub.add_parser("set", help="Set exposure parameters validated against live PropertyDesc.")
    p_set.add_argument("--iso", help="Target ISO (e.g. 100, 400, Auto).")
    p_set.add_argument("--aperture", help="Target aperture (e.g. 4.5, 8.0).")
    p_set.add_argument("--shutter", help="Target shutter speed (e.g. 1/125, 1/6, 2).")
    p_set.add_argument("--no-verify", action="store_true", help="Skip readback verification.")

    p_shoot = sub.add_parser("shoot", help="Capture one still frame.")
    p_shoot.add_argument("--save-to", choices=["host", "camera", "both"], default="host")
    p_shoot.add_argument("--out", help="Download directory (required for host/both).")
    p_shoot.add_argument(
        "--mode",
        choices=["press_shutter", "press_shutter_no_af", "take_picture"],
        default="press_shutter",
    )
    p_shoot.add_argument("--timeout", type=float, default=15.0)

    p_evf = sub.add_parser("evf-frame", help="Capture one Live View EVF JPEG frame.")
    p_evf.add_argument("--out", required=True, help="Output JPEG file path.")

    p_web = sub.add_parser("web", help="Launch the zero-dependency local browser studio UI.")
    p_web.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    p_web.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765).")
    p_web.add_argument("--capture-dir", default="captures", help="Root folder for saved captures.")
    p_web.add_argument("--open", action="store_true", help="Open the UI in the default browser.")

    p_node = sub.add_parser(
        "node",
        help="Run a thin headless USB camera node (ideal for Raspberry Pi Zero 2 W).",
    )
    p_node.add_argument("--name", help="Friendly node name (defaults to machine hostname).")
    p_node.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0 for LAN/Tailscale).")
    p_node.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765).")
    p_node.add_argument("--capture-dir", default="captures", help="Local buffer folder for captures.")
    p_node.add_argument(
        "--token",
        default=None,
        help="Optional Bearer token protecting /api/* (defaults to EDSDK_NODE_TOKEN env var).",
    )
    p_node.add_argument("--no-announce", action="store_true", help="Disable UDP LAN discovery beacon.")
    p_node.add_argument(
        "--beacon-port",
        type=int,
        default=DEFAULT_BEACON_PORT,
        help=f"UDP discovery beacon port (default: {DEFAULT_BEACON_PORT}).",
    )
    p_node.add_argument(
        "--auto-connect",
        action="store_true",
        help="Attempt to connect camera at startup (continues cleanly if no camera is attached yet).",
    )

    p_hub = sub.add_parser(
        "hub",
        help="Launch the Multi-Camera Studio Hub aggregating remote Pi Zero / LAN camera nodes.",
    )
    p_hub.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    p_hub.add_argument("--port", type=int, default=8770, help="Bind port (default: 8770).")
    p_hub.add_argument("--capture-dir", default="hub_captures", help="Hub folder for pulled & processed files.")
    p_hub.add_argument(
        "--node",
        action="append",
        default=[],
        help="Pre-register a remote node as URL or NAME=URL (repeatable).",
    )
    p_hub.add_argument(
        "--token",
        default=None,
        help="Optional Bearer token applied to pre-registered --node URLs (defaults to EDSDK_NODE_TOKEN).",
    )
    p_hub.add_argument(
        "--with-local",
        action="store_true",
        help="Also start an embedded local USB camera node and attach it to the Hub.",
    )
    p_hub.add_argument("--open", action="store_true", help="Open the Hub UI in the default browser.")

    sub.add_parser("imaging-status", help="Show optional [imaging] dependency availability and IR presets.")

    p_ir = sub.add_parser("ir-prep", help="Offline IR / full-spectrum RAW prep (.CR3/.CR2 -> 16-bit TIFF/JPEG/PNG).")
    p_ir.add_argument("input_path", help="Input RAW file or folder of RAW files.")
    p_ir.add_argument("--out", required=True, help="Output file (for single file) or directory (for batch).")
    p_ir.add_argument("--preset", choices=sorted(IR_PRESETS.keys()), default="720nm_classic")
    p_ir.add_argument("--format", dest="out_format", choices=["tiff16", "jpeg", "png"], default="tiff16")

    p_fits = sub.add_parser("raw-to-fits", help="Offline Canon RAW (.CR3/.CR2) -> linear 16-bit FITS converter.")
    p_fits.add_argument("input_path", help="Input RAW file.")
    p_fits.add_argument("--out", required=True, help="Output .fits file path.")
    p_fits.add_argument("--frame-type", default="LIGHT", help="FITS IMAGETYP (LIGHT, DARK, FLAT, BIAS).")
    p_fits.add_argument("--demosaic", action="store_true", help="Write demosaiced 3-plane RGB FITS instead of raw CFA.")

    return parser


def _serve_with_os_pump(server: Any) -> None:
    """Run HTTP server while keeping macOS main-thread CFRunLoop alive for ptpcamerad."""
    if sys.platform != "darwin":
        server.serve_forever()
        return
    from edsdk_bridge.runtime.os_pump import MacOsRunLoopPump

    pump = MacOsRunLoopPump(slice_seconds=0.02)
    pump.on_thread_start()
    t = threading.Thread(target=server.serve_forever, name="edsdk-http-darwin", daemon=True)
    t.start()
    try:
        while t.is_alive():
            pump.pump_once()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        t.join(timeout=2.0)
        pump.on_thread_exit()


def _parse_node_spec(spec: str, default_token: str | None) -> dict[str, Any]:
    raw = spec.strip()
    if "=" in raw and not raw.startswith(("http://", "https://")):
        name, url = raw.split("=", 1)
        return {"name": name.strip(), "url": url.strip(), "token": default_token}
    return {"url": raw, "token": default_token}


def _run_hub(args: argparse.Namespace) -> int:
    default_token = args.token if args.token is not None else os.environ.get("EDSDK_NODE_TOKEN")
    initial_nodes = [_parse_node_spec(spec, default_token) for spec in args.node]
    local_mgr: CameraManager | None = None
    local_server = None
    local_thread: threading.Thread | None = None

    try:
        if args.with_local:
            local_mgr = _make_manager(args)
            local_mgr.__enter__()
            local_server = create_web_server(
                local_mgr,
                host="127.0.0.1",
                port=0,
                capture_root=Path(args.capture_dir) / "_local_node",
                node_name="local",
            )
            try:
                local_server.controller.connect(args.camera)
            except Exception:
                pass
            local_port = local_server.server_address[1]
            local_thread = threading.Thread(
                target=local_server.serve_forever,
                name="edsdk-hub-local-node",
                daemon=True,
            )
            local_thread.start()
            initial_nodes.insert(0, {"node_id": "local", "name": "Local USB", "url": f"http://127.0.0.1:{local_port}"})

        hub_server = create_hub_server(
            host=args.host,
            port=args.port,
            capture_root=args.capture_dir,
            initial_nodes=initial_nodes,
        )
        url = f"http://{args.host}:{hub_server.server_address[1]}/"
        print(
            f"edsdk-bridge Multi-Camera Hub running at {url} "
            f"(nodes={len(initial_nodes)}, Ctrl+C to stop)",
            flush=True,
        )
        if args.open:
            webbrowser.open(url)
        try:
            hub_server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            hub_server.server_close()
        return 0
    finally:
        if local_server is not None:
            local_server.shutdown()
            local_server.controller.shutdown()
            local_server.server_close()
        if local_thread is not None:
            local_thread.join(timeout=2.0)
        if local_mgr is not None:
            local_mgr.__exit__(None, None, None)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "tools":
        # Pure metadata dump — never needs a camera or DLL.
        dummy_mgr = CameraManager.from_fake(FakeEdSdkLibrary([]))
        reg = ToolRegistry(dummy_mgr)
        payload = {"ok": True, "tools": reg.list_tools(include_mutating=not args.read_only)}
        _emit(payload, as_json=args.json)
        return 0

    if args.command == "imaging-status":
        _emit(
            {"ok": True, "imaging": imaging_status(), "ir_presets": sorted(IR_PRESETS.keys())},
            as_json=args.json,
        )
        return 0

    if args.command == "ir-prep":
        try:
            src = Path(args.input_path).expanduser().resolve()
            if src.is_dir():
                res_list = batch_prep_ir_folder(
                    src, args.out, preset=args.preset, output_format=args.out_format
                )
                _emit({"ok": True, "count": len(res_list), "results": [r.to_dict() for r in res_list]}, as_json=args.json)
            else:
                res_one = prep_ir_raw(src, args.out, preset=args.preset, output_format=args.out_format)
                _emit({"ok": True, "result": res_one.to_dict()}, as_json=args.json)
            return 0
        except BridgeError as exc:
            _emit({"ok": False, "error": exc.to_dict()}, as_json=args.json)
            return 1

    if args.command == "raw-to-fits":
        try:
            fits_res = raw_to_fits_16bit(
                args.input_path,
                args.out,
                frame_type=args.frame_type,
                demosaic=args.demosaic,
            )
            _emit({"ok": True, "result": fits_res.to_dict()}, as_json=args.json)
            return 0
        except BridgeError as exc:
            _emit({"ok": False, "error": exc.to_dict()}, as_json=args.json)
            return 1

    if args.command == "hub":
        try:
            return _run_hub(args)
        except BridgeError as exc:
            _emit({"ok": False, "error": exc.to_dict()}, as_json=args.json)
            return 1
        except Exception as exc:
            _emit({"ok": False, "error": {"error_type": type(exc).__name__, "message": str(exc)}}, as_json=args.json)
            return 1

    try:
        with _make_manager(args) as mgr:
            if args.command == "web":
                server = create_web_server(
                    mgr,
                    host=args.host,
                    port=args.port,
                    capture_root=args.capture_dir,
                )
                url = f"http://{args.host}:{server.server_address[1]}/"
                print(f"edsdk-bridge studio running at {url} (Ctrl+C to stop)", flush=True)
                if args.open:
                    webbrowser.open(url)
                try:
                    _serve_with_os_pump(server)
                except KeyboardInterrupt:
                    pass
                finally:
                    server.controller.shutdown()
                    server.server_close()
                return 0

            if args.command == "node":
                token = args.token if args.token is not None else os.environ.get("EDSDK_NODE_TOKEN")
                server = create_web_server(
                    mgr,
                    host=args.host,
                    port=args.port,
                    capture_root=args.capture_dir,
                    node_name=args.name,
                    auth_token=token,
                    auto_reconnect_camera=args.camera if args.auto_connect else None,
                )
                if args.auto_connect:
                    try:
                        server.controller.connect(args.camera)
                        info = server.controller.node_info()
                        print(
                            f"edsdk-bridge node '{info['node_name']}' auto-connected camera: {info['camera_model']}",
                            flush=True,
                        )
                    except Exception as exc:
                        print(
                            f"edsdk-bridge node: no camera auto-connected at startup ({exc}); waiting for connection.",
                            flush=True,
                        )
                beacon: NodeBeaconBroadcaster | None = None
                actual_port = server.server_address[1]
                if not args.no_announce:
                    beacon = NodeBeaconBroadcaster(
                        server.controller.node_info,
                        http_port=actual_port,
                        beacon_port=args.beacon_port,
                    )
                    beacon.start()
                auth_state = "token-protected" if token else "open-LAN"
                print(
                    f"edsdk-bridge node '{server.controller.node_name}' listening on "
                    f"http://{args.host}:{actual_port}/ ({auth_state}, beacon={'off' if args.no_announce else args.beacon_port}, Ctrl+C to stop)",
                    flush=True,
                )
                try:
                    _serve_with_os_pump(server)
                except KeyboardInterrupt:
                    pass
                finally:
                    if beacon is not None:
                        beacon.stop()
                    server.controller.shutdown()
                    server.server_close()
                return 0

            if args.command == "list":
                cams = [c.to_dict() for c in mgr.list_cameras()]
                _emit({"ok": True, "cameras": cams}, as_json=args.json)
                return 0

            with mgr.open(args.camera) as cam:
                if args.command == "inspect":
                    _emit({"ok": True, "snapshot": cam.snapshot()}, as_json=args.json)
                elif args.command == "capabilities":
                    caps = {k: v.to_dict() for k, v in cam.get_exposure_capabilities().items()}
                    _emit({"ok": True, "capabilities": caps}, as_json=args.json)
                elif args.command == "get":
                    _emit({"ok": True, "exposure": cam.get_exposure().to_dict()}, as_json=args.json)
                elif args.command == "card-list":
                    files = [f.to_dict() for f in cam.list_card_files()]
                    _emit({"ok": True, "count": len(files), "files": files}, as_json=args.json)
                elif args.command == "set":
                    exp = cam.set_exposure(
                        iso=args.iso,
                        aperture=args.aperture,
                        shutter_speed=args.shutter,
                        verify=not args.no_verify,
                    )
                    _emit({"ok": True, "exposure": exp.to_dict()}, as_json=args.json)
                elif args.command == "shoot":
                    res = cam.shoot(
                        save_to=args.save_to,
                        download_dir=args.out,
                        mode=args.mode,
                        timeout=args.timeout,
                    )
                    _emit({"ok": True, "capture": res.to_dict()}, as_json=args.json)
                elif args.command == "evf-frame":
                    out_path = Path(args.out).expanduser().resolve()
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    with cam.live_view("pc"):
                        frame = cam.capture_evf_frame()
                    out_path.write_bytes(frame.jpeg_bytes)
                    meta = frame.to_dict()
                    meta["output_path"] = str(out_path)
                    _emit({"ok": True, "evf_frame": meta}, as_json=args.json)
        return 0
    except BridgeError as exc:
        _emit({"ok": False, "error": exc.to_dict()}, as_json=args.json)
        return 1
    except Exception as exc:
        _emit({"ok": False, "error": {"error_type": type(exc).__name__, "message": str(exc)}}, as_json=args.json)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
