"""Multi-Camera Studio Hub aggregating local and remote Pi Zero 2 W camera nodes.

Keeps low-RAM camera nodes (e.g., Raspberry Pi Zero 2 W with 512 MB RAM) strictly
thin — streaming raw EVF JPEGs and `.CR3` files over LAN/Tailscale — while the Hub
coordinates synchronized multi-camera capture, SHA-256 verified pull-and-prune
transfers, proxied full-control Studio workbenches, and off-device `[imaging]`
IR/Astro RAW processing.
"""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import mimetypes
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from edsdk_bridge.errors import BridgeError, RefusalError
from edsdk_bridge.imaging import IR_PRESETS, imaging_status, prep_ir_raw
from edsdk_bridge.models import DownloadedFile, utc_now_iso
from edsdk_bridge.remote.discovery import DEFAULT_BEACON_PORT, discover_lan_nodes

HUB_STATIC_DIR = Path(__file__).resolve().parent / "static"


def _slugify(raw: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw.strip().lower()).strip("-")
    return slug[:32] or "node"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _pillow_available() -> bool:
    try:
        import PIL.Image  # noqa: F401

        return True
    except ImportError:
        return False


def _scale_program_jpeg(
    jpeg: bytes,
    *,
    width: int,
    height: int,
    fit: str = "cover",
    quality: int = 86,
) -> bytes:
    """Optionally upscale/crop a Program JPEG frame (e.g. 1920x1080 16:9) on the Hub."""
    try:
        from PIL import Image
    except ImportError as exc:
        raise RefusalError(
            "Hub Program scaling (?width=&height=) requires Pillow. "
            'Install with: pip install "edsdk-bridge[imaging]"',
            capability="hub_program_scale",
        ) from exc

    tw = max(160, min(3840, int(width)))
    th = max(90, min(2160, int(height)))
    fit_mode = fit.lower().strip()
    resample = Image.Resampling.BILINEAR

    with Image.open(io.BytesIO(jpeg)) as im:
        rgb = im.convert("RGB")
        sw, sh = rgb.size
        if sw <= 0 or sh <= 0:
            return jpeg
        if fit_mode == "contain":
            scale = min(tw / sw, th / sh)
            nw = max(1, int(round(sw * scale)))
            nh = max(1, int(round(sh * scale)))
            resized = rgb.resize((nw, nh), resample=resample)
            canvas = Image.new("RGB", (tw, th), (0, 0, 0))
            canvas.paste(resized, ((tw - nw) // 2, (th - nh) // 2))
            out_im = canvas
        else:
            # Default: "cover" — center-crop to exact target aspect ratio (e.g. 3:2 -> 16:9)
            src_ratio = sw / sh
            dst_ratio = tw / th
            if src_ratio > dst_ratio:
                crop_w = int(round(sh * dst_ratio))
                left = max(0, (sw - crop_w) // 2)
                cropped = rgb.crop((left, 0, left + crop_w, sh))
            else:
                crop_h = int(round(sw / dst_ratio))
                top = max(0, (sh - crop_h) // 2)
                cropped = rgb.crop((0, top, sw, top + crop_h))
            out_im = cropped.resize((tw, th), resample=resample)

        buf = io.BytesIO()
        out_im.save(buf, format="JPEG", quality=max(50, min(95, int(quality))))
        return buf.getvalue()


@dataclass
class HubNodeConfig:
    node_id: str
    name: str
    url: str  # Normalized without trailing slash, e.g. http://192.168.1.42:8765
    token: str | None = None
    added_at: str = field(default_factory=utc_now_iso)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "name": self.name,
            "url": self.url,
            "has_token": bool(self.token),
            "added_at": self.added_at,
        }


class HubController:
    """Thread-safe multi-node fleet manager with off-device pull & IR prep."""

    def __init__(
        self,
        *,
        capture_root: str | Path = "hub_captures",
        initial_nodes: list[dict[str, Any]] | None = None,
    ) -> None:
        self._capture_root = Path(capture_root).expanduser().resolve()
        self._capture_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._nodes: dict[str, HubNodeConfig] = {}
        self._capture_index: dict[str, Path] = {}
        self._recent_captures: list[dict[str, Any]] = []
        self._program_node_id: str | None = None
        self._program_auto_quality: bool = True
        self._program_cuts: int = 0
        self._program_last_cut_at: str | None = None

        if initial_nodes:
            for item in initial_nodes:
                self.add_node(
                    url=str(item["url"]),
                    name=item.get("name"),
                    token=item.get("token"),
                    node_id=item.get("node_id"),
                )

    @property
    def capture_root(self) -> Path:
        return self._capture_root

    def _resolve_capture_subdir(self, raw_subdir: str | None) -> Path:
        if not raw_subdir or not str(raw_subdir).strip():
            return self._capture_root
        clean = str(raw_subdir).strip().replace("\\", "/")
        candidate = (self._capture_root / clean).resolve()
        try:
            candidate.relative_to(self._capture_root)
        except ValueError as exc:
            raise RefusalError(
                f"Capture subfolder '{raw_subdir}' escapes Hub capture root '{self._capture_root}'.",
                capability="capture_path",
                requested=raw_subdir,
            ) from exc
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate

    def _record_local_file(self, path: Path, *, node_id: str, sha256: str | None = None) -> dict[str, Any]:
        digest = sha256 or _sha256_file(path)
        p = path.resolve()
        key = f"{node_id}_{digest[:12]}_{p.name}"
        entry = DownloadedFile(filename=p.name, path=str(p), size_bytes=p.stat().st_size, sha256=digest).to_dict()
        entry["key"] = key
        entry["node_id"] = node_id
        entry["is_jpeg"] = p.suffix.lower() in (".jpg", ".jpeg", ".png")
        with self._lock:
            self._capture_index[key] = p
            self._recent_captures.insert(0, entry)
            self._recent_captures = self._recent_captures[:80]
        return entry

    def get_capture_file_path(self, key: str) -> Path | None:
        with self._lock:
            p = self._capture_index.get(key)
        if p is not None and p.is_file():
            return p
        return None

    # --- Node Registry ---

    def add_node(
        self,
        *,
        url: str,
        name: str | None = None,
        token: str | None = None,
        node_id: str | None = None,
    ) -> dict[str, Any]:
        raw_url = str(url).strip().rstrip("/")
        parsed = urllib.parse.urlparse(raw_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise RefusalError(
                f"Invalid node URL '{url}'. Expected http://host:port or https://host:port.",
                capability="hub_node_url",
                requested=url,
            )
        clean_name = (str(name).strip() if name else parsed.hostname or "node")
        base_id = _slugify(node_id or clean_name)
        clean_token = str(token).strip() if token and str(token).strip() else None
        with self._lock:
            # Avoid duplicate identical URLs
            for existing in self._nodes.values():
                if existing.url == raw_url:
                    existing.name = clean_name
                    if clean_token is not None:
                        existing.token = clean_token
                    return {"node": existing.to_public_dict()}
            nid = base_id
            suffix = 2
            while nid in self._nodes:
                nid = f"{base_id}-{suffix}"
                suffix += 1
            cfg = HubNodeConfig(node_id=nid, name=clean_name, url=raw_url, token=clean_token)
            self._nodes[nid] = cfg
        return {"node": cfg.to_public_dict()}

    def remove_node(self, node_id: str) -> dict[str, Any]:
        clean_id = str(node_id).strip()
        with self._lock:
            removed = self._nodes.pop(clean_id, None)
            if removed is not None and self._program_node_id == removed.node_id:
                self._program_node_id = None
        if removed is None:
            raise RefusalError(f"Node '{node_id}' not found in Hub.", capability="hub_node", requested=node_id)
        return {"removed": removed.node_id}

    def get_node(self, node_id: str) -> HubNodeConfig:
        with self._lock:
            cfg = self._nodes.get(node_id)
        if cfg is None:
            raise RefusalError(f"Unknown Hub node '{node_id}'.", capability="hub_node", requested=node_id)
        return cfg

    # --- Remote HTTP helpers ---

    def _node_request_json(
        self,
        cfg: HubNodeConfig,
        method: str,
        api_path: str,
        body: dict[str, Any] | None = None,
        *,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers: dict[str, str] = {}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if cfg.token:
            headers["Authorization"] = f"Bearer {cfg.token}"
        req = urllib.request.Request(f"{cfg.url}{api_path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {"ok": False, "error": {"message": "non-object JSON"}}
        except urllib.error.HTTPError as exc:
            try:
                parsed = json.loads(exc.read().decode("utf-8"))
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
            return {"ok": False, "error": {"message": f"HTTP {exc.code}: {exc.reason}"}}
        except Exception as exc:
            return {"ok": False, "error": {"message": str(exc)}}

    def _download_node_file(
        self,
        cfg: HubNodeConfig,
        file_key: str,
        dest_path: Path,
        expected_sha256: str | None = None,
        *,
        timeout: float = 60.0,
    ) -> tuple[Path, str]:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        headers: dict[str, str] = {}
        if cfg.token:
            headers["Authorization"] = f"Bearer {cfg.token}"
        qs = urllib.parse.urlencode({"key": file_key})
        req = urllib.request.Request(f"{cfg.url}/api/captures/file?{qs}", headers=headers, method="GET")
        h = hashlib.sha256()
        with urllib.request.urlopen(req, timeout=timeout) as resp, dest_path.open("wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
        actual_sha = h.hexdigest()
        if expected_sha256 and actual_sha.lower() != expected_sha256.lower():
            dest_path.unlink(missing_ok=True)
            raise RefusalError(
                f"SHA-256 mismatch pulling '{file_key}' from node '{cfg.node_id}' "
                f"(expected {expected_sha256[:12]}, got {actual_sha[:12]}).",
                capability="hub_pull_integrity",
            )
        return dest_path, actual_sha

    # --- Fleet Polling & Discovery ---

    def _poll_one_node(self, cfg: HubNodeConfig) -> dict[str, Any]:
        info_resp = self._node_request_json(cfg, "GET", "/api/node/info", timeout=2.5)
        if not info_resp.get("ok"):
            return {
                **cfg.to_public_dict(),
                "online": False,
                "error": (info_resp.get("error") or {}).get("message", "unreachable"),
                "info": None,
            }
        info = {k: v for k, v in info_resp.items() if k != "ok"}
        return {
            **cfg.to_public_dict(),
            "online": True,
            "error": None,
            "info": info,
        }

    def fleet_status(self) -> dict[str, Any]:
        with self._lock:
            configs = list(self._nodes.values())
            recent = list(self._recent_captures[:24])
        if not configs:
            nodes_out: list[dict[str, Any]] = []
        else:
            with ThreadPoolExecutor(max_workers=min(8, len(configs))) as pool:
                nodes_out = list(pool.map(self._poll_one_node, configs))
        return {
            "capture_root": str(self._capture_root),
            "imaging": imaging_status(),
            "ir_presets": [p.to_dict() for p in IR_PRESETS.values()],
            "program": self.program_status(),
            "nodes": nodes_out,
            "recent_captures": recent,
        }

    # --- Multi-Camera Live Program Switcher (OBS / Virtual Camera Output) ---

    @property
    def program_node_id(self) -> str | None:
        with self._lock:
            return self._program_node_id

    def program_status(self) -> dict[str, Any]:
        with self._lock:
            nid = self._program_node_id
            cfg = self._nodes.get(nid) if nid else None
            return {
                "active_node_id": cfg.node_id if cfg else None,
                "active_node_name": cfg.name if cfg else None,
                "auto_quality": self._program_auto_quality,
                "cuts": self._program_cuts,
                "last_cut_at": self._program_last_cut_at,
                "scaling_ready": _pillow_available(),
            }

    def _demote_standby_nodes(self, active_node_id: str) -> None:
        with self._lock:
            others = [cfg for nid, cfg in self._nodes.items() if nid != active_node_id]
        for cfg in others:
            info = self._node_request_json(cfg, "GET", "/api/node/info", timeout=2.0)
            if info.get("ok") and info.get("live_view_active") and info.get("live_view_output") == "pc":
                self._node_request_json(
                    cfg,
                    "POST",
                    "/api/liveview/start",
                    {"output": "pc_small", "fallback_pc": True},
                    timeout=3.0,
                )

    def select_program(
        self,
        node_id: str | None,
        *,
        auto_quality: bool | None = None,
        ensure_live_view: bool = True,
    ) -> dict[str, Any]:
        """Cut the Hub's persistent Program Output stream to `node_id` (or off-air when None)."""
        with self._lock:
            if auto_quality is not None:
                self._program_auto_quality = bool(auto_quality)
            use_auto = self._program_auto_quality

        if node_id is None or not str(node_id).strip():
            with self._lock:
                self._program_node_id = None
            return {"program": self.program_status()}

        cfg = self.get_node(str(node_id).strip())
        if ensure_live_view:
            resp = self._node_request_json(
                cfg,
                "POST",
                "/api/liveview/start",
                {"output": "pc"},
                timeout=8.0,
            )
            if not resp.get("ok"):
                err_msg = (resp.get("error") or {}).get("message", "unable to start Live View on node")
                raise RefusalError(
                    f"Cannot cut Program to '{cfg.name}': {err_msg}",
                    capability="hub_program_select",
                    requested=cfg.node_id,
                )

        with self._lock:
            self._program_node_id = cfg.node_id
            self._program_cuts += 1
            self._program_last_cut_at = utc_now_iso()

        if use_auto:
            threading.Thread(
                target=self._demote_standby_nodes,
                args=(cfg.node_id,),
                name="edsdk-hub-demote-standby",
                daemon=True,
            ).start()

        return {"program": self.program_status()}

    def grab_program_jpeg(
        self,
        *,
        width: int | None = None,
        height: int | None = None,
        fit: str = "cover",
        timeout: float = 5.0,
    ) -> bytes:
        """Fetch one JPEG frame from the currently active Program camera (optional Hub-side scaling)."""
        nid = self.program_node_id
        if not nid:
            raise RefusalError(
                "No camera is currently active on Program. Call POST /hub/api/program/select first.",
                capability="hub_program",
            )
        cfg = self.get_node(nid)
        headers: dict[str, str] = {}
        if cfg.token:
            headers["Authorization"] = f"Bearer {cfg.token}"
        req = urllib.request.Request(f"{cfg.url}/api/liveview/frame", headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                jpeg = resp.read()
        except Exception as exc:
            raise RefusalError(
                f"Failed to fetch Program frame from node '{cfg.node_id}': {exc}",
                capability="hub_program_frame",
            ) from exc
        if width and height:
            return _scale_program_jpeg(jpeg, width=width, height=height, fit=fit)
        return jpeg

    def discover_nodes(self, *, timeout_s: float = 2.0, beacon_port: int = DEFAULT_BEACON_PORT) -> dict[str, Any]:
        discovered = discover_lan_nodes(timeout_s=timeout_s, beacon_port=beacon_port)
        return {"count": len(discovered), "discovered": discovered}

    # --- Synchronized Multi-Camera Capture + Off-Device Pull & IR Prep ---

    def fleet_shoot(self, body: dict[str, Any]) -> dict[str, Any]:
        raw_ids = body.get("node_ids")
        with self._lock:
            if raw_ids:
                targets = [self.get_node(str(nid)) for nid in raw_ids]
            else:
                targets = list(self._nodes.values())
        if not targets:
            raise RefusalError("No camera nodes registered in Hub.", capability="hub_fleet_shoot")

        save_to = str(body.get("save_to", "host"))
        mode = str(body.get("mode", "press_shutter_no_af"))
        pull_to_hub = bool(body.get("pull_to_hub", True)) and save_to in ("host", "both")
        delete_from_node = bool(body.get("delete_from_node", False)) and pull_to_hub
        ir_preset = body.get("ir_preset")
        ir_preset_str = str(ir_preset).strip() if ir_preset and str(ir_preset).strip() not in ("", "none") else None
        ir_format = str(body.get("ir_format", "tiff16"))
        subdir = str(body.get("subdir", "fleet_sync"))
        hub_dir = self._resolve_capture_subdir(subdir)

        barrier = threading.Barrier(len(targets))

        def _fire_one(cfg: HubNodeConfig) -> dict[str, Any]:
            try:
                barrier.wait(timeout=5.0)
            except threading.BrokenBarrierError:
                pass
            resp = self._node_request_json(
                cfg,
                "POST",
                "/api/capture/shoot",
                {"save_to": save_to, "mode": mode, "subdir": subdir},
                timeout=30.0,
            )
            if not resp.get("ok"):
                return {"node_id": cfg.node_id, "ok": False, "error": resp.get("error")}

            cap = resp.get("capture", {})
            recent = resp.get("recent_captures", [])
            key_by_sha = {r.get("sha256"): r.get("key") for r in recent if r.get("key")}
            pulled: list[dict[str, Any]] = []
            prepped: list[dict[str, Any]] = []
            pruned_keys: list[str] = []

            if pull_to_hub:
                node_out_dir = hub_dir / cfg.node_id
                for f in cap.get("files", []):
                    sha = f.get("sha256")
                    fkey = key_by_sha.get(sha)
                    if not fkey:
                        continue
                    fname = Path(str(f.get("filename", "capture.bin"))).name
                    dst = node_out_dir / f"{sha[:8]}_{fname}"
                    saved_path, actual_sha = self._download_node_file(cfg, fkey, dst, expected_sha256=sha)
                    pulled.append(self._record_local_file(saved_path, node_id=cfg.node_id, sha256=actual_sha))
                    if delete_from_node:
                        ack = self._node_request_json(
                            cfg,
                            "POST",
                            "/api/captures/ack-delete",
                            {"key": fkey, "sha256": actual_sha},
                            timeout=10.0,
                        )
                        if ack.get("ok") and ack.get("deleted"):
                            pruned_keys.append(fkey)
                    if ir_preset_str and saved_path.suffix.lower() in (".cr3", ".cr2", ".dng"):
                        ext_map = {"tiff16": ".tif", "jpeg": ".jpg", "png": ".png"}
                        out_p = node_out_dir / f"{saved_path.stem}_{ir_preset_str}{ext_map.get(ir_format, '.tif')}"
                        p_res = prep_ir_raw(saved_path, out_p, preset=ir_preset_str, output_format=ir_format)
                        self._record_local_file(Path(p_res.output_path), node_id=cfg.node_id, sha256=p_res.sha256)
                        prepped.append(p_res.to_dict())

            return {
                "node_id": cfg.node_id,
                "ok": True,
                "capture": cap,
                "pulled": pulled,
                "pruned_keys": pruned_keys,
                "prepped": prepped,
            }

        with ThreadPoolExecutor(max_workers=len(targets)) as pool:
            results = list(pool.map(_fire_one, targets))
        return {
            "count": len(results),
            "all_ok": all(r.get("ok") for r in results),
            "results": results,
            "recent_captures": list(self._recent_captures[:24]),
        }

    def pull_and_prep_capture(self, body: dict[str, Any]) -> dict[str, Any]:
        cfg = self.get_node(str(body["node_id"]))
        file_key = str(body["key"]).strip()
        expected_sha = body.get("sha256")
        preset = str(body.get("preset", "720nm_classic"))
        output_format = str(body.get("output_format", "tiff16"))
        delete_from_node = bool(body.get("delete_from_node", False))
        subdir = str(body.get("subdir", "hub_ir_prep"))
        out_dir = self._resolve_capture_subdir(subdir) / cfg.node_id

        safe_name = Path(file_key.split("_", 1)[-1]).name or "raw.cr3"
        raw_path, actual_sha = self._download_node_file(
            cfg,
            file_key,
            out_dir / safe_name,
            expected_sha256=str(expected_sha) if expected_sha else None,
        )
        pulled_entry = self._record_local_file(raw_path, node_id=cfg.node_id, sha256=actual_sha)
        pruned = False
        if delete_from_node:
            ack = self._node_request_json(
                cfg,
                "POST",
                "/api/captures/ack-delete",
                {"key": file_key, "sha256": actual_sha},
                timeout=10.0,
            )
            pruned = bool(ack.get("ok") and ack.get("deleted"))

        ext_map = {"tiff16": ".tif", "jpeg": ".jpg", "png": ".png"}
        out_file = out_dir / f"{raw_path.stem}_{preset}{ext_map.get(output_format, '.tif')}"
        prep_res = prep_ir_raw(raw_path, out_file, preset=preset, output_format=output_format)
        self._record_local_file(Path(prep_res.output_path), node_id=cfg.node_id, sha256=prep_res.sha256)
        return {
            "pulled": pulled_entry,
            "pruned_from_node": pruned,
            "prep": prep_res.to_dict(),
            "recent_captures": list(self._recent_captures[:24]),
        }


class HubHttpServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        controller: HubController,
    ) -> None:
        self.controller = controller
        super().__init__(server_address, _HubRequestHandler)


class _HubRequestHandler(BaseHTTPRequestHandler):
    server: HubHttpServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return None

    def _send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

    def _send_bytes(self, data: bytes, content_type: str, status: int = HTTPStatus.OK) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise RefusalError("JSON request body must be an object.", capability="http_json")
        return parsed

    def _handle_api(self, fn: Any) -> None:
        try:
            data = fn()
            self._send_json({"ok": True, **data})
        except RefusalError as exc:
            self._send_json({"ok": False, "error": exc.to_dict()}, status=HTTPStatus.BAD_REQUEST)
        except BridgeError as exc:
            self._send_json({"ok": False, "error": exc.to_dict()}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        except (KeyError, ValueError, json.JSONDecodeError) as exc:
            self._send_json(
                {"ok": False, "error": {"error_type": "invalid_request", "message": str(exc)}},
                status=HTTPStatus.BAD_REQUEST,
            )

    def _proxy_to_node(self, method: str, node_id: str, sub_path: str, query: str) -> None:
        try:
            cfg = self.server.controller.get_node(node_id)
        except RefusalError as exc:
            self._send_json({"ok": False, "error": exc.to_dict()}, HTTPStatus.NOT_FOUND)
            return

        parsed = urllib.parse.urlparse(cfg.url)
        target_path = "/" + sub_path.lstrip("/")
        if query:
            target_path = f"{target_path}?{query}"

        body_bytes = None
        if method == "POST":
            length = int(self.headers.get("Content-Length", "0") or "0")
            body_bytes = self.rfile.read(length) if length > 0 else b""

        headers: dict[str, str] = {}
        if self.headers.get("Content-Type"):
            headers["Content-Type"] = self.headers["Content-Type"]
        if cfg.token:
            headers["Authorization"] = f"Bearer {cfg.token}"

        is_stream = target_path.startswith(("/api/liveview/stream", "/api/events"))
        conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(parsed.hostname or "127.0.0.1", parsed.port or (443 if parsed.scheme == "https" else 80), timeout=30.0)
        try:
            conn.request(method, target_path, body=body_bytes, headers=headers)
            resp = conn.getresponse()
            self.send_response(resp.status)
            for hk, hv in resp.getheaders():
                lk = hk.lower()
                if lk in ("transfer-encoding", "connection", "keep-alive"):
                    continue
                self.send_header(hk, hv)
            self.end_headers()
            chunk_size = 4096 if is_stream else 65536
            while True:
                chunk = resp.read(chunk_size)
                if not chunk:
                    break
                self.wfile.write(chunk)
                if is_stream:
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception as exc:
            self._send_json(
                {"ok": False, "error": {"error_type": "proxy_error", "message": str(exc)}},
                HTTPStatus.BAD_GATEWAY,
            )
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        ctrl = self.server.controller

        if path == "/" or path == "/index.html":
            self._send_bytes((HUB_STATIC_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
            return
        if path.startswith("/static/"):
            rel = path.removeprefix("/static/")
            candidate = (HUB_STATIC_DIR / rel).resolve()
            try:
                candidate.relative_to(HUB_STATIC_DIR.resolve())
            except ValueError:
                self._send_json({"ok": False, "error": {"message": "forbidden"}}, HTTPStatus.FORBIDDEN)
                return
            if not candidate.is_file():
                self._send_json({"ok": False, "error": {"message": "not found"}}, HTTPStatus.NOT_FOUND)
                return
            ctype, _ = mimetypes.guess_type(str(candidate))
            self._send_bytes(candidate.read_bytes(), ctype or "application/octet-stream")
            return

        # Proxy /hub/node/<node_id>/... straight to the target node (ensuring trailing slash for root)
        if path.startswith("/hub/node/"):
            rest = path.removeprefix("/hub/node/")
            parts = rest.split("/", 1)
            node_id = parts[0]
            if len(parts) == 1:
                self.send_response(HTTPStatus.MOVED_PERMANENTLY)
                self.send_header("Location", f"/hub/node/{node_id}/")
                self.end_headers()
                return
            self._proxy_to_node("GET", node_id, parts[1], parsed.query)
            return

        if path == "/hub/api/nodes":
            self._handle_api(ctrl.fleet_status)
        elif path == "/hub/api/program/status":
            self._handle_api(lambda: {"program": ctrl.program_status()})
        elif path == "/hub/api/program/frame":
            w = int(qs["width"][0]) if qs.get("width", [""])[0].isdigit() else None
            h = int(qs["height"][0]) if qs.get("height", [""])[0].isdigit() else None
            fit = qs.get("fit", ["cover"])[0]
            try:
                jpeg = ctrl.grab_program_jpeg(width=w, height=h, fit=fit)
                self._send_bytes(jpeg, "image/jpeg")
            except BridgeError as exc:
                self._send_json({"ok": False, "error": exc.to_dict()}, HTTPStatus.BAD_REQUEST)
        elif path == "/hub/api/program/stream":
            try:
                fps = float(qs.get("fps", ["25"])[0])
            except ValueError:
                fps = 25.0
            w = int(qs["width"][0]) if qs.get("width", [""])[0].isdigit() else None
            h = int(qs["height"][0]) if qs.get("height", [""])[0].isdigit() else None
            fit = qs.get("fit", ["cover"])[0]
            self._stream_program_mjpeg(target_fps=fps, width=w, height=h, fit=fit)
        elif path == "/hub/api/captures/file":
            key = qs.get("key", [""])[0]
            fpath = ctrl.get_capture_file_path(key)
            if fpath is None:
                self._send_json({"ok": False, "error": {"message": "capture file not found"}}, HTTPStatus.NOT_FOUND)
                return
            ctype, _ = mimetypes.guess_type(str(fpath))
            self._send_bytes(fpath.read_bytes(), ctype or "application/octet-stream")
        else:
            self._send_json({"ok": False, "error": {"message": f"unknown route '{path}'"}}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        ctrl = self.server.controller

        if path.startswith("/hub/node/"):
            rest = path.removeprefix("/hub/node/")
            parts = rest.split("/", 1)
            node_id = parts[0]
            sub_path = parts[1] if len(parts) > 1 else ""
            self._proxy_to_node("POST", node_id, sub_path, parsed.query)
            return

        if path == "/hub/api/nodes/add":
            body = self._read_json_body()
            self._handle_api(
                lambda: ctrl.add_node(
                    url=str(body["url"]),
                    name=body.get("name"),
                    token=body.get("token"),
                    node_id=body.get("node_id"),
                )
            )
        elif path == "/hub/api/nodes/remove":
            self._handle_api(lambda: ctrl.remove_node(str(self._read_json_body()["node_id"])))
        elif path == "/hub/api/nodes/discover":
            body = self._read_json_body()
            self._handle_api(lambda: ctrl.discover_nodes(timeout_s=float(body.get("timeout_s", 1.5))))
        elif path == "/hub/api/fleet/shoot":
            self._handle_api(lambda: ctrl.fleet_shoot(self._read_json_body()))
        elif path == "/hub/api/nodes/pull-prep":
            self._handle_api(lambda: ctrl.pull_and_prep_capture(self._read_json_body()))
        elif path == "/hub/api/program/select":
            body = self._read_json_body()
            self._handle_api(
                lambda: ctrl.select_program(
                    body.get("node_id"),
                    auto_quality=body.get("auto_quality"),
                    ensure_live_view=bool(body.get("ensure_live_view", True)),
                )
            )
        else:
            self._send_json({"ok": False, "error": {"message": f"unknown route '{path}'"}}, HTTPStatus.NOT_FOUND)

    @staticmethod
    def _read_one_mjpeg_frame(resp: http.client.HTTPResponse) -> bytes | None:
        """Read one complete JPEG part from a persistent upstream multipart MJPEG stream."""
        content_length: int | None = None
        # Scan multipart headers until blank line
        for _ in range(32):
            line = resp.readline(4096)
            if not line:
                return None
            low = line.strip().lower()
            if low.startswith(b"content-length:"):
                try:
                    content_length = int(low.split(b":", 1)[1].strip())
                except ValueError:
                    content_length = None
            elif low == b"" and content_length is not None:
                break
        if content_length is None or content_length <= 0 or content_length > 20_000_000:
            return None
        buf = bytearray()
        while len(buf) < content_length:
            chunk = resp.read(content_length - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def _stream_program_mjpeg(
        self,
        *,
        target_fps: float = 25.0,
        width: int | None = None,
        height: int | None = None,
        fit: str = "cover",
    ) -> None:
        """Unified persistent MJPEG Program stream for OBS Studio / browser switcher.

        Maintains ONE persistent upstream TCP stream to the active Program node (no
        per-frame TCP handshake churn) and hot-cuts transparently when
        `POST /hub/api/program/select` switches cameras without closing OBS's connection.
        """
        import socket as _socket

        ctrl = self.server.controller
        boundary = b"edsdkprogram"
        fps_clamped = max(1.0, min(30.0, float(target_fps)))
        try:
            self.connection.setsockopt(_socket.IPPROTO_TCP, _socket.TCP_NODELAY, 1)
        except OSError:
            pass
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={boundary.decode()}")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()

        current_node_id: str | None = None
        upstream_conn: http.client.HTTPConnection | None = None
        upstream_resp: http.client.HTTPResponse | None = None

        def _close_upstream() -> None:
            nonlocal upstream_conn, upstream_resp, current_node_id
            if upstream_conn is not None:
                try:
                    upstream_conn.close()
                except Exception:
                    pass
            upstream_conn = None
            upstream_resp = None
            current_node_id = None

        try:
            while True:
                target_id = ctrl.program_node_id
                if not target_id:
                    _close_upstream()
                    time.sleep(0.1)
                    continue

                # Hot-cut: open a single persistent upstream MJPEG stream when target changes
                if target_id != current_node_id or upstream_resp is None:
                    _close_upstream()
                    try:
                        cfg = ctrl.get_node(target_id)
                        parsed = urllib.parse.urlparse(cfg.url)
                        conn_cls = (
                            http.client.HTTPSConnection
                            if parsed.scheme == "https"
                            else http.client.HTTPConnection
                        )
                        upstream_conn = conn_cls(
                            parsed.hostname or "127.0.0.1",
                            parsed.port or (443 if parsed.scheme == "https" else 80),
                            timeout=2.0,
                        )
                        hdrs: dict[str, str] = {}
                        if cfg.token:
                            hdrs["Authorization"] = f"Bearer {cfg.token}"
                        upstream_conn.request(
                            "GET",
                            f"/api/liveview/stream?fps={fps_clamped:.1f}",
                            headers=hdrs,
                        )
                        if upstream_conn.sock is not None:
                            try:
                                upstream_conn.sock.setsockopt(_socket.IPPROTO_TCP, _socket.TCP_NODELAY, 1)
                            except OSError:
                                pass
                        resp = upstream_conn.getresponse()
                        if resp.status != HTTPStatus.OK:
                            _close_upstream()
                            time.sleep(0.15)
                            continue
                        upstream_resp = resp
                        current_node_id = target_id
                    except Exception:
                        _close_upstream()
                        time.sleep(0.15)
                        continue

                try:
                    jpeg = self._read_one_mjpeg_frame(upstream_resp)
                except TimeoutError:
                    # Re-check if program_node_id changed while waiting for frame
                    continue
                except Exception:
                    _close_upstream()
                    time.sleep(0.1)
                    continue

                if jpeg is None:
                    _close_upstream()
                    time.sleep(0.1)
                    continue

                if width and height:
                    try:
                        jpeg = _scale_program_jpeg(jpeg, width=width, height=height, fit=fit)
                    except BridgeError:
                        pass

                header = (
                    b"--"
                    + boundary
                    + b"\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(jpeg)).encode("ascii")
                    + b"\r\n\r\n"
                )
                self.wfile.write(header)
                self.wfile.write(jpeg)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return
        finally:
            _close_upstream()


def create_hub_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8770,
    capture_root: str | Path = "hub_captures",
    initial_nodes: list[dict[str, Any]] | None = None,
) -> HubHttpServer:
    """Create a zero-dependency Multi-Camera Hub server aggregating remote/local camera nodes."""
    controller = HubController(capture_root=capture_root, initial_nodes=initial_nodes)
    return HubHttpServer((host, port), controller)
