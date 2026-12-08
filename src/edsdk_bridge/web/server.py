"""Zero-dependency HTTP + MJPEG Live View + SSE server for edsdk-bridge.

Serves both:
- A clean browser UI (`GET /`) demonstrating every major edsdk-bridge capability
  (multi-camera discovery, Live View MJPEG streaming, click-to-AF, manual focus jog,
  capability-driven exposure controls, single/bulb capture with JPEG preview,
  EV bracketing with preflight validation, lens-drive focus stacking, intervalometer,
  SD card browser, live camera event log, and AI-agent ToolRegistry explorer).
- A clean JSON REST API (`/api/*`) + MJPEG stream (`/api/liveview/stream`) +
  SSE event stream (`/api/events`) backed by `CameraManager` and `EdSdkActor`.

Binds to `127.0.0.1` by default for safety. Zero third-party runtime dependencies.
"""

from __future__ import annotations

import hmac
import json
import mimetypes
import platform
import queue
import shutil
import socket
import struct
import threading
import time
import urllib.parse
from contextlib import contextmanager
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from edsdk_bridge.abi.errors import EdsErrorCode
from edsdk_bridge.agent import ToolRegistry
from edsdk_bridge.camera import CameraManager, CameraSession
from edsdk_bridge.errors import BridgeError, EdSdkError, RefusalError
from edsdk_bridge.imaging import (
    IR_PRESETS,
    batch_prep_ir_folder,
    calibrate_astro_session,
    find_flat_exposure,
    imaging_status,
    prep_ir_raw,
    run_focus_sweep,
    score_evf_focus,
    transform_evf_ir_jpeg,
)
from edsdk_bridge.models import CameraEvent, DownloadedFile, utc_now_iso
from edsdk_bridge.workflows import (
    BracketPlan,
    BracketStep,
    FocusStackPlan,
    IntervalPlan,
    generate_ev_brackets,
    run_bracket_sequence,
    run_focus_stack,
    run_intervalometer,
    validate_bracket_plan,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@dataclass
class _JobState:
    job_id: str
    kind: str
    status: str = "running"  # running, completed, cancelled, error
    current: int = 0
    total: int = 0
    detail: str = ""
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    started_at: str = field(default_factory=utc_now_iso)
    finished_at: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "status": self.status,
            "current": self.current,
            "total": self.total,
            "detail": self.detail,
            "result": self.result,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class BridgeWebController:
    """Thread-safe application controller shared across HTTP request threads."""

    def __init__(
        self,
        manager: CameraManager,
        *,
        capture_root: str | Path = "captures",
        node_name: str | None = None,
        auth_token: str | None = None,
        auto_reconnect_camera: int | None = None,
    ) -> None:
        self._manager = manager
        self._capture_root = Path(capture_root).expanduser().resolve()
        self._capture_root.mkdir(parents=True, exist_ok=True)
        self._node_name = (node_name or socket.gethostname() or "edsdk-node").strip()
        self._auth_token = auth_token.strip() if auth_token and auth_token.strip() else None
        self._started_monotonic = time.monotonic()
        self._lock = threading.RLock()
        self._auto_reconnect_camera = auto_reconnect_camera
        self._manual_disconnect = False
        self._want_live_view_on_reconnect = False
        self._reconnect_stop = threading.Event()
        self._reconnect_thread: threading.Thread | None = None

        self._session: CameraSession | None = None
        self._unsub_events: Any = None
        self._live_view_active = False
        self._live_view_output = "pc"
        self._live_view_preview_mode = "none"
        self._live_view_zoom = 1
        self._evf_width: int | None = None
        self._evf_height: int | None = None
        self._evf_fps: float = 0.0
        self._evf_last_frame_ts: float | None = None
        self._evf_cond = threading.Condition()
        self._evf_latest_jpeg: bytes | None = None
        self._evf_latest_seq: int = 0
        self._evf_pump_stop = threading.Event()
        self._evf_pump_pause_count: int = 0
        self._evf_pump_thread: threading.Thread | None = None
        self._recent_captures: list[dict[str, Any]] = []
        self._capture_index: dict[str, Path] = {}

        self._event_lock = threading.Lock()
        self._event_history: list[dict[str, Any]] = []
        self._sse_clients: list[queue.Queue[dict[str, Any]]] = []

        self._job_counter = 0
        self._active_job: _JobState | None = None
        self._job_history: list[_JobState] = []

        # Relative focus position tracker (EDSDK DriveLensEvf is relative-only on bodies
        # such as EOS R10 where kEdsPropID_FocusPosition returns PROTECTION_VIOLATION).
        self._focus_pos = 0
        self._focus_min = -80
        self._focus_max = 80
        self._focus_mark_a: int | None = None
        self._focus_mark_b: int | None = None
        self._focus_note = "Relative step tracker (no absolute lens encoder)"

        self._registry = ToolRegistry(manager)
        if self._auto_reconnect_camera is not None:
            self._start_reconnect_watcher()

    _DISCONNECT_ERROR_CODES: frozenset[int] = frozenset(
        {
            int(EdsErrorCode.EDS_ERR_COMM_DISCONNECTED),
            int(EdsErrorCode.EDS_ERR_DEVICE_NOT_FOUND),
            int(EdsErrorCode.EDS_ERR_SESSION_NOT_OPEN),
            int(EdsErrorCode.EDS_ERR_DEVICE_INVALID),
        }
    )

    def _start_reconnect_watcher(self) -> None:
        if self._reconnect_thread is not None and self._reconnect_thread.is_alive():
            return
        self._reconnect_stop.clear()
        self._reconnect_thread = threading.Thread(
            target=self._reconnect_loop,
            name=f"edsdk-reconnect-{self._node_name}",
            daemon=True,
        )
        self._reconnect_thread.start()

    def _reconnect_loop(self) -> None:
        while not self._reconnect_stop.wait(3.0):
            if self._manual_disconnect or self._auto_reconnect_camera is None:
                continue
            with self._lock:
                already_open = self._session is not None and self._session.is_open
            if already_open:
                continue
            try:
                cams = self._manager.list_cameras()
                if len(cams) <= self._auto_reconnect_camera:
                    continue
                self.connect(self._auto_reconnect_camera)
                if self._want_live_view_on_reconnect:
                    try:
                        self.start_live_view(self._live_view_output or "pc")
                    except Exception:
                        pass
            except Exception:
                continue

    def _force_cleanup_dead_session(self, reason: str = "camera_shutdown") -> None:
        """Tear down a stale/disconnected camera session cleanly so reconnects succeed."""
        was_live = self._live_view_active
        self._live_view_active = False
        self._stop_evf_pump()
        with self._lock:
            if was_live:
                self._want_live_view_on_reconnect = True
            self._live_view_active = False
            self._evf_fps = 0.0
            if self._unsub_events is not None:
                try:
                    self._unsub_events()
                except Exception:
                    pass
                self._unsub_events = None
            sess = self._session
            self._session = None
        if sess is not None:
            try:
                sess.close()
            except Exception:
                pass
        self._emit_event({"type": "status", "connected": False, "reason": reason})

    @property
    def node_name(self) -> str:
        return self._node_name

    _FOCUS_SPEED_WEIGHTS: dict[int, int] = {1: 1, 2: 4, 3: 16}

    def _reset_focus_tracker(self, note: str = "Relative step tracker (no absolute lens encoder)") -> None:
        with self._lock:
            self._focus_pos = 0
            self._focus_min = -80
            self._focus_max = 80
            self._focus_mark_a = None
            self._focus_mark_b = None
            self._focus_note = note

    def _expand_focus_bounds(self, pos: int) -> None:
        while pos < self._focus_min:
            self._focus_min -= 40
        while pos > self._focus_max:
            self._focus_max += 40

    def _focus_state_dict(self) -> dict[str, Any]:
        with self._lock:
            span = (
                abs(self._focus_mark_b - self._focus_mark_a)
                if self._focus_mark_a is not None and self._focus_mark_b is not None
                else None
            )
            return {
                "mode": "relative_steps",
                "absolute_encoder": False,
                "position": self._focus_pos,
                "min": self._focus_min,
                "max": self._focus_max,
                "mark_a": self._focus_mark_a,
                "mark_b": self._focus_mark_b,
                "span_ab": span,
                "speed_weights": dict(self._FOCUS_SPEED_WEIGHTS),
                "note": self._focus_note,
            }

    @property
    def capture_root(self) -> Path:
        return self._capture_root

    def _emit_event(self, payload: dict[str, Any]) -> None:
        with self._event_lock:
            self._event_history.append(payload)
            if len(self._event_history) > 200:
                self._event_history = self._event_history[-200:]
            clients = list(self._sse_clients)
        for q in clients:
            try:
                q.put_nowait(payload)
            except queue.Full:
                pass

    def _on_camera_event(self, event: CameraEvent) -> None:
        if event.kind == "state" and event.name == "Shutdown":
            was_live = self._live_view_active
            self._live_view_active = False
            if was_live:
                self._want_live_view_on_reconnect = True
            threading.Thread(
                target=self._force_cleanup_dead_session,
                args=("camera_shutdown",),
                name="edsdk-shutdown-cleanup",
                daemon=True,
            ).start()
        self._emit_event({"type": "camera_event", "event": event.to_dict()})

    def subscribe_sse(self) -> tuple[queue.Queue[dict[str, Any]], list[dict[str, Any]]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=128)
        with self._event_lock:
            history = list(self._event_history[-30:])
            self._sse_clients.append(q)
        return q, history

    def unsubscribe_sse(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._event_lock:
            if q in self._sse_clients:
                self._sse_clients.remove(q)

    def _require_session(self) -> CameraSession:
        with self._lock:
            if self._session is None or not self._session.is_open:
                raise RefusalError(
                    "No camera is currently connected. Call POST /api/cameras/connect first.",
                    capability="camera_connection",
                )
            return self._session

    def _require_no_active_job(self) -> None:
        with self._lock:
            if self._active_job is not None and self._active_job.status == "running":
                raise RefusalError(
                    f"Workflow job '{self._active_job.job_id}' ({self._active_job.kind}) is already running.",
                    capability="workflow_concurrency",
                )

    def _resolve_capture_subdir(self, raw_subdir: str | None) -> Path:
        if not raw_subdir or not str(raw_subdir).strip():
            return self._capture_root
        clean = str(raw_subdir).strip().replace("\\", "/")
        candidate = (self._capture_root / clean).resolve()
        try:
            candidate.relative_to(self._capture_root)
        except ValueError as exc:
            raise RefusalError(
                f"Capture subfolder '{raw_subdir}' escapes capture root '{self._capture_root}'.",
                capability="capture_path",
                requested=raw_subdir,
            ) from exc
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate

    def _record_files(self, files: tuple[DownloadedFile, ...] | list[DownloadedFile]) -> None:
        with self._lock:
            for f in files:
                p = Path(f.path).resolve()
                key = f"{f.sha256[:12]}_{f.filename}"
                self._capture_index[key] = p
                entry = f.to_dict()
                entry["key"] = key
                entry["is_jpeg"] = p.suffix.lower() in (".jpg", ".jpeg")
                self._recent_captures.insert(0, entry)
            self._recent_captures = self._recent_captures[:60]

    def get_capture_file_path(self, key: str) -> Path | None:
        with self._lock:
            p = self._capture_index.get(key)
        if p is not None and p.is_file():
            return p
        return None

    def ack_delete_capture(self, body: dict[str, Any]) -> dict[str, Any]:
        """Delete a stored capture file only after verifying the caller's SHA-256 hash.

        Designed for low-storage Pi Zero 2 W camera nodes: the Hub downloads a `.CR3`,
        verifies its SHA-256 locally, and calls this endpoint to safely reclaim microSD space.
        """
        key = str(body.get("key", "")).strip()
        expected_sha = str(body.get("sha256", "")).strip().lower()
        if not key or not expected_sha:
            raise RefusalError(
                "ack-delete requires both 'key' and verified 'sha256'.",
                capability="capture_ack_delete",
            )
        with self._lock:
            p = self._capture_index.get(key)
            rec = next((c for c in self._recent_captures if c.get("key") == key), None)
            if p is None or rec is None:
                raise RefusalError(
                    f"Capture key '{key}' not found on node.",
                    capability="capture_ack_delete",
                    requested=key,
                )
            actual_sha = str(rec.get("sha256", "")).lower()
            if not hmac.compare_digest(actual_sha, expected_sha):
                raise RefusalError(
                    "Refusing delete: supplied sha256 does not match node file sha256.",
                    capability="capture_ack_delete",
                    requested=expected_sha[:12],
                )
            existed = p.is_file()
            if existed:
                p.unlink(missing_ok=True)
            self._capture_index.pop(key, None)
            self._recent_captures = [c for c in self._recent_captures if c.get("key") != key]
        return {"deleted": existed, "key": key, "sha256": actual_sha}

    @staticmethod
    def _read_cpu_temp_c() -> float | None:
        thermal = Path("/sys/class/thermal/thermal_zone0/temp")
        try:
            if thermal.is_file():
                raw = thermal.read_text(encoding="utf-8").strip()
                return round(int(raw) / 1000.0, 1)
        except Exception:
            pass
        return None

    @staticmethod
    def _parse_jpeg_size(jpeg: bytes) -> tuple[int, int] | None:
        """Read (width, height) from baseline/progressive JPEG SOF marker in pure stdlib."""
        if len(jpeg) < 4 or jpeg[0] != 0xFF or jpeg[1] != 0xD8:
            return None
        i = 2
        n = len(jpeg)
        while i + 4 <= n:
            if jpeg[i] != 0xFF:
                i += 1
                continue
            while i < n and jpeg[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = jpeg[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", jpeg[i : i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3) and seg_len >= 7:
                h, w = struct.unpack(">HH", jpeg[i + 3 : i + 7])
                return int(w), int(h)
            i += seg_len
        return None

    def node_info(self) -> dict[str, Any]:
        """Lightweight node health & telemetry endpoint for Pi Zero / PC / multi-camera Hub polling."""
        from edsdk_bridge import __version__

        usage = shutil.disk_usage(self._capture_root)
        sys_name = platform.system().lower()
        os_label = {"windows": "Windows", "darwin": "macOS", "linux": "Linux"}.get(sys_name, sys_name)
        with self._lock:
            connected = self._session is not None and self._session.is_open
            model = self._session.descriptor.model if connected and self._session is not None else None
            job_status = self._active_job.status if self._active_job is not None else None
            job_kind = self._active_job.kind if self._active_job is not None else None
            cap_count = len(self._recent_captures)
            live_view = self._live_view_active
            lv_output = self._live_view_output
            evf_w = self._evf_width
            evf_h = self._evf_height
            evf_fps = round(self._evf_fps, 1) if (live_view and self._evf_last_frame_ts and (time.monotonic() - self._evf_last_frame_ts) < 3.0) else 0.0
        return {
            "node_name": self._node_name,
            "hostname": socket.gethostname(),
            "platform": sys_name,
            "os_label": os_label,
            "arch": platform.machine().lower(),
            "version": __version__,
            "uptime_s": round(time.monotonic() - self._started_monotonic, 1),
            "disk_free_bytes": int(usage.free),
            "disk_total_bytes": int(usage.total),
            "cpu_temp_c": self._read_cpu_temp_c(),
            "connected": connected,
            "camera_model": model,
            "live_view_active": live_view,
            "live_view_output": lv_output,
            "evf_width": evf_w,
            "evf_height": evf_h,
            "evf_fps": evf_fps,
            "active_job_kind": job_kind,
            "active_job_status": job_status,
            "recent_capture_count": cap_count,
            "imaging_ready": imaging_status()["imaging_ready"],
            "auth_required": self._auth_token is not None,
        }

    def check_auth(self, auth_header: str | None, query_token: str | None) -> bool:
        if self._auth_token is None:
            return True
        if auth_header and auth_header.startswith("Bearer "):
            cand = auth_header[7:].strip()
            if hmac.compare_digest(cand, self._auth_token):
                return True
        if query_token and hmac.compare_digest(query_token.strip(), self._auth_token):
            return True
        return False

    # --- Camera lifecycle & state ---

    def list_cameras(self) -> dict[str, Any]:
        cams = [c.to_dict() for c in self._manager.list_cameras()]
        return {"cameras": cams, "connected": self._session is not None and self._session.is_open}

    def connect(self, index: int = 0) -> dict[str, Any]:
        self._manual_disconnect = False
        with self._lock:
            self._require_no_active_job()
            if self._session is not None:
                self.disconnect()
                self._manual_disconnect = False
            session = self._manager.open(index)
            self._session = session
            self._unsub_events = session.subscribe_events(self._on_camera_event)
            self._live_view_active = False
            self._reset_focus_tracker()
            snap = session.snapshot()
        self._emit_event({"type": "status", "connected": True, "model": snap["info"]["model"]})
        return {"connected": True, "snapshot": snap, "focus": self._focus_state_dict()}

    def disconnect(self) -> dict[str, Any]:
        self._manual_disconnect = True
        self._want_live_view_on_reconnect = False
        was_live = self._live_view_active
        self._live_view_active = False
        self._stop_evf_pump()
        with self._lock:
            self._require_no_active_job()
            self._live_view_active = False
            if self._unsub_events is not None:
                try:
                    self._unsub_events()
                except Exception:
                    pass
                self._unsub_events = None
            if self._session is not None:
                if was_live:
                    try:
                        self._session.stop_live_view()
                    except Exception:
                        pass
                try:
                    self._session.close()
                finally:
                    self._session = None
        self._emit_event({"type": "status", "connected": False})
        return {"connected": False}

    def status(self) -> dict[str, Any]:
        with self._lock:
            connected = self._session is not None and self._session.is_open
            snap = self._session.snapshot() if connected and self._session is not None else None
            job = self._active_job.to_dict() if self._active_job is not None else None
            return {
                "connected": connected,
                "live_view_active": self._live_view_active,
                "live_view_output": self._live_view_output,
                "live_view_preview_mode": self._live_view_preview_mode,
                "live_view_zoom": self._live_view_zoom,
                "capture_root": str(self._capture_root),
                "snapshot": snap,
                "focus": self._focus_state_dict(),
                "imaging": imaging_status(),
                "ir_presets": [p.to_dict() for p in IR_PRESETS.values()],
                "active_job": job,
                "recent_captures": list(self._recent_captures[:24]),
            }

    # --- Exposure & Focus ---

    def set_exposure(self, body: dict[str, Any]) -> dict[str, Any]:
        self._require_no_active_job()
        cam = self._require_session()
        exp = cam.set_exposure(
            iso=body.get("iso"),
            aperture=body.get("aperture"),
            shutter_speed=body.get("shutter_speed"),
            verify=bool(body.get("verify", True)),
        )
        return {"exposure": exp.to_dict()}

    def set_white_balance(self, body: dict[str, Any]) -> dict[str, Any]:
        self._require_no_active_job()
        cam = self._require_session()
        mode = body.get("mode")
        temp_raw = body.get("color_temperature_k")
        temp_k = int(temp_raw) if temp_raw not in (None, "") else None
        wb = cam.set_white_balance(mode=str(mode) if mode not in (None, "") else None, color_temperature_k=temp_k)
        return {"white_balance": wb.to_dict()}

    @contextmanager
    def _pause_evf_pump(self) -> Any:
        with self._evf_cond:
            self._evf_pump_pause_count += 1
        try:
            yield
        finally:
            with self._evf_cond:
                self._evf_pump_pause_count = max(0, self._evf_pump_pause_count - 1)
                self._evf_cond.notify_all()

    def _start_evf_pump(self) -> None:
        with self._evf_cond:
            self._evf_latest_jpeg = None
            self._evf_pump_stop.clear()
            if self._evf_pump_thread is not None and self._evf_pump_thread.is_alive():
                self._evf_cond.notify_all()
                return
            t = threading.Thread(
                target=self._evf_pump_loop,
                name=f"edsdk-evf-pump-{self._node_name}",
                daemon=True,
            )
            self._evf_pump_thread = t
            t.start()

    def _stop_evf_pump(self) -> None:
        self._evf_pump_stop.set()
        with self._evf_cond:
            t = self._evf_pump_thread
            self._evf_pump_thread = None
            self._evf_latest_jpeg = None
            self._evf_cond.notify_all()
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)

    def _grab_evf_once(self) -> bytes:
        cam = self._require_session()
        jpeg = cam.capture_evf_frame().jpeg_bytes
        mode = self._live_view_preview_mode
        if mode and mode != "none":
            try:
                jpeg = transform_evf_ir_jpeg(jpeg, mode=mode)
            except RefusalError:
                self._live_view_preview_mode = "none"
        return jpeg

    def _publish_evf_frame(self, jpeg: bytes) -> None:
        dims = self._parse_jpeg_size(jpeg)
        now = time.monotonic()
        with self._lock:
            if dims is not None:
                self._evf_width, self._evf_height = dims
            if self._evf_last_frame_ts is not None:
                dt = now - self._evf_last_frame_ts
                if 0.005 < dt < 5.0:
                    inst = 1.0 / dt
                    self._evf_fps = inst if self._evf_fps <= 0.0 else (0.7 * self._evf_fps + 0.3 * inst)
            self._evf_last_frame_ts = now
        with self._evf_cond:
            self._evf_latest_jpeg = jpeg
            self._evf_latest_seq += 1
            self._evf_cond.notify_all()

    def _evf_pump_loop(self) -> None:
        """Single-producer EVF broadcaster eliminating multi-client EdSdkActor contention."""
        while not self._evf_pump_stop.is_set() and self._live_view_active:
            if self._evf_pump_pause_count > 0 or (
                self._active_job is not None and self._active_job.status == "running"
            ):
                time.sleep(0.02)
                continue
            try:
                jpeg = self._grab_evf_once()
                self._publish_evf_frame(jpeg)
                # Brief yield so exposure/focus/shutter calls never starve
                time.sleep(0.002)
            except EdSdkError as exc:
                if exc.code in self._DISCONNECT_ERROR_CODES:
                    threading.Thread(
                        target=self._force_cleanup_dead_session,
                        args=("comm_disconnected",),
                        name="edsdk-comm-cleanup",
                        daemon=True,
                    ).start()
                    return
                if exc.code in (
                    int(EdsErrorCode.EDS_ERR_OBJECT_NOTREADY),
                    int(EdsErrorCode.EDS_ERR_DEVICE_BUSY),
                ):
                    time.sleep(0.008)
                    continue
                time.sleep(0.05)
            except BridgeError:
                time.sleep(0.05)
            except Exception:
                time.sleep(0.05)

    def wait_next_evf_jpeg(self, last_seq: int, *, timeout: float = 1.0) -> tuple[int, bytes] | None:
        """Wait for the next broadcast EVF frame strictly newer than `last_seq`."""
        deadline = time.monotonic() + max(0.05, float(timeout))
        with self._evf_cond:
            while self._live_view_active and (
                self._evf_latest_jpeg is None or self._evf_latest_seq == last_seq
            ):
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return None
                self._evf_cond.wait(timeout=rem)
            if not self._live_view_active or self._evf_latest_jpeg is None:
                return None
            return self._evf_latest_seq, self._evf_latest_jpeg

    def start_live_view(self, output: str = "pc", *, fallback_pc: bool = False) -> dict[str, Any]:
        self._require_no_active_job()
        cam = self._require_session()
        applied = output
        with self._pause_evf_pump():
            try:
                cam.start_live_view(output=output)
            except EdSdkError:
                if fallback_pc and output in ("pc_small", "tft_and_pc_small"):
                    applied = "pc" if output == "pc_small" else "tft_and_pc"
                    cam.start_live_view(output=applied)
                else:
                    raise
            with self._lock:
                self._live_view_active = True
                self._live_view_output = applied
                self._evf_last_frame_ts = None
            with self._evf_cond:
                self._evf_latest_jpeg = None
        self._start_evf_pump()
        return {"live_view_active": True, "output": applied}

    def stop_live_view(self) -> dict[str, Any]:
        self._require_no_active_job()
        cam = self._require_session()
        with self._lock:
            self._live_view_active = False
            self._evf_fps = 0.0
        self._stop_evf_pump()
        cam.stop_live_view()
        return {"live_view_active": False}

    def grab_evf_jpeg(self, *, retries: int = 8) -> bytes:
        self._require_session()
        if not self._live_view_active:
            raise RefusalError(
                "Live View is not active. Call POST /api/liveview/start first.",
                capability="evf_live_view",
            )
        # Fast path: serve latest frame from single-producer EVF broadcaster (zero contention!)
        with self._evf_cond:
            if (
                self._evf_latest_jpeg is not None
                and self._evf_last_frame_ts is not None
                and (time.monotonic() - self._evf_last_frame_ts) < 0.5
            ):
                return self._evf_latest_jpeg
            pump_alive = self._evf_pump_thread is not None and self._evf_pump_thread.is_alive()
        if pump_alive:
            res = self.wait_next_evf_jpeg(0, timeout=1.5)
            if res is not None:
                return res[1]

        last_err: Exception | None = None
        for _ in range(max(1, retries)):
            try:
                jpeg = self._grab_evf_once()
                self._publish_evf_frame(jpeg)
                return jpeg
            except EdSdkError as exc:
                if exc.code in (
                    int(EdsErrorCode.EDS_ERR_OBJECT_NOTREADY),
                    int(EdsErrorCode.EDS_ERR_DEVICE_BUSY),
                ):
                    last_err = exc
                    time.sleep(0.015)
                    continue
                raise
        if last_err is not None:
            raise last_err
        raise RefusalError("Unable to fetch EVF frame.", capability="evf_live_view")

    def drive_focus(self, body: dict[str, Any]) -> dict[str, Any]:
        self._require_no_active_job()
        cam = self._require_session()
        direction = str(body.get("direction", "far")).lower().strip()
        speed = int(body.get("speed", 2))
        steps = int(body.get("steps", 1))
        cam.drive_focus(direction, speed=speed, steps=steps)
        sign = 1 if direction == "far" else -1
        weight = self._FOCUS_SPEED_WEIGHTS.get(speed, 1)
        with self._lock:
            self._focus_pos += sign * weight * steps
            self._expand_focus_bounds(self._focus_pos)
            self._focus_note = "Relative step tracker (no absolute lens encoder)"
        return {
            "direction": direction,
            "speed": speed,
            "steps": steps,
            "focus": self._focus_state_dict(),
        }

    def seek_focus(self, body: dict[str, Any]) -> dict[str, Any]:
        """Drive focus toward a relative slider target using greedy multi-speed pulses."""
        self._require_no_active_job()
        cam = self._require_session()
        target = int(body["target"])
        max_speed = int(body.get("max_speed", 3))
        if max_speed not in (1, 2, 3):
            raise RefusalError(
                f"max_speed must be 1, 2, or 3 (got {max_speed}).",
                capability="focus_seek",
                requested=max_speed,
                allowed=[1, 2, 3],
            )
        with self._lock:
            delta = target - self._focus_pos
        if abs(delta) > 400:
            raise RefusalError(
                f"Single focus seek delta ({delta}) exceeds safety cap of +/-400 units.",
                capability="focus_seek",
                requested=delta,
            )
        if delta == 0:
            return {"moved": 0, "pulses": 0, "focus": self._focus_state_dict()}

        direction = "far" if delta > 0 else "near"
        remaining = abs(delta)
        sign = 1 if delta > 0 else -1
        pulses_sent = 0
        moved = 0
        # Decompose into coarse-to-fine pulses up to max_speed
        for speed in (3, 2, 1):
            if speed > max_speed:
                continue
            w = self._FOCUS_SPEED_WEIGHTS[speed]
            count = remaining // w
            if count > 0:
                cam.drive_focus(direction, speed=speed, steps=count)
                pulses_sent += count
                step_units = count * w
                remaining -= step_units
                moved += sign * step_units
                with self._lock:
                    self._focus_pos += sign * step_units
                    self._expand_focus_bounds(self._focus_pos)
        with self._lock:
            self._focus_note = "Relative step tracker (no absolute lens encoder)"
        return {"moved": moved, "pulses": pulses_sent, "focus": self._focus_state_dict()}

    def mark_focus(self, body: dict[str, Any]) -> dict[str, Any]:
        """Update relative focus origin (Zero) or A/B rack-focus markers."""
        action = str(body.get("action", "")).lower().strip()
        with self._lock:
            if action == "zero":
                shift = self._focus_pos
                self._focus_pos = 0
                if self._focus_mark_a is not None:
                    self._focus_mark_a -= shift
                if self._focus_mark_b is not None:
                    self._focus_mark_b -= shift
                self._focus_min = min(-80, self._focus_mark_a or 0, self._focus_mark_b or 0)
                self._focus_max = max(80, self._focus_mark_a or 0, self._focus_mark_b or 0)
                self._focus_note = "Zeroed at current focus plane"
            elif action == "set_a":
                self._focus_mark_a = self._focus_pos
            elif action == "set_b":
                self._focus_mark_b = self._focus_pos
            elif action == "clear_marks":
                self._focus_mark_a = None
                self._focus_mark_b = None
            else:
                raise RefusalError(
                    f"Unsupported focus mark action '{action}'.",
                    capability="focus_mark",
                    requested=action,
                    allowed=["zero", "set_a", "set_b", "clear_marks"],
                )
        return {"action": action, "focus": self._focus_state_dict()}

    def autofocus(self) -> dict[str, Any]:
        self._require_no_active_job()
        cam = self._require_session()
        cam.autofocus()
        self._reset_focus_tracker("Reset to 0 after AF (camera moved lens directly)")
        return {"autofocus": "triggered", "focus": self._focus_state_dict()}

    def set_af_point(self, body: dict[str, Any]) -> dict[str, Any]:
        self._require_no_active_job()
        cam = self._require_session()
        x = int(body["x"])
        y = int(body["y"])
        lock = bool(body.get("lock", False))
        cam.set_af_point(x, y, lock=lock)
        return {"x": x, "y": y, "lock": lock}

    # --- Single Shot & Bulb ---

    def shoot(self, body: dict[str, Any]) -> dict[str, Any]:
        self._require_no_active_job()
        cam = self._require_session()
        save_to = str(body.get("save_to", "host"))
        mode = str(body.get("mode", "press_shutter_no_af"))
        out_dir = self._resolve_capture_subdir(body.get("subdir")) if save_to in ("host", "both") else None
        with self._pause_evf_pump():
            res = cam.shoot(save_to=save_to, download_dir=out_dir, mode=mode)
        self._record_files(res.files)
        self._emit_event({"type": "capture", "capture": res.to_dict()})
        return {"capture": res.to_dict(), "recent_captures": list(self._recent_captures[:24])}

    def bulb_shoot(self, body: dict[str, Any]) -> dict[str, Any]:
        self._require_no_active_job()
        cam = self._require_session()
        duration = float(body.get("duration_seconds", 2.0))
        save_to = str(body.get("save_to", "host"))
        out_dir = self._resolve_capture_subdir(body.get("subdir")) if save_to in ("host", "both") else None
        with self._pause_evf_pump():
            res = cam.bulb_shoot(duration, save_to=save_to, download_dir=out_dir)
        self._record_files(res.files)
        self._emit_event({"type": "capture", "capture": res.to_dict()})
        return {"capture": res.to_dict(), "recent_captures": list(self._recent_captures[:24])}

    # --- Card Browser ---

    def list_card_files(self) -> dict[str, Any]:
        self._require_no_active_job()
        cam = self._require_session()
        files = [f.to_dict() for f in cam.list_card_files()]
        return {"count": len(files), "files": files}

    def download_card_files(self, body: dict[str, Any]) -> dict[str, Any]:
        self._require_no_active_job()
        cam = self._require_session()
        max_files_raw = body.get("max_files")
        max_files = int(max_files_raw) if max_files_raw is not None else None
        out_dir = self._resolve_capture_subdir(body.get("subdir") or "card_downloads")
        files = cam.download_card_files(out_dir, max_files=max_files, newest_first=True)
        self._record_files(files)
        return {"count": len(files), "files": [f.to_dict() for f in files]}

    # --- Live View Zoom, Metrics, IR Prep & Astro Sequences ---

    def set_live_view_zoom(self, body: dict[str, Any]) -> dict[str, Any]:
        self._require_no_active_job()
        cam = self._require_session()
        zoom = int(body.get("zoom", 1))
        cam.set_evf_zoom(zoom)
        with self._lock:
            self._live_view_zoom = zoom
        return {"zoom": zoom}

    def set_live_view_preview_mode(self, body: dict[str, Any]) -> dict[str, Any]:
        mode = str(body.get("mode", "none")).lower().strip()
        if mode != "none":
            if mode not in ("ir_false_color", "ir_mono", "astro_stretch"):
                raise RefusalError(
                    f"Unsupported preview mode '{mode}'.",
                    capability="evf_preview_mode",
                    requested=mode,
                    allowed=["none", "ir_false_color", "ir_mono", "astro_stretch"],
                )
            st = imaging_status()
            if not st["live_preview_ready"]:
                raise RefusalError(
                    f"Live View IR/Astro preview requires numpy + Pillow. Install with: {st['install_hint']}",
                    capability="optional_dependency:imaging",
                )
        with self._lock:
            self._live_view_preview_mode = mode
        return {"live_view_preview_mode": mode}

    def live_view_metrics(self) -> dict[str, Any]:
        cam = self._require_session()
        if not self._live_view_active:
            raise RefusalError(
                "Live View is not active. Start Live View first to measure focus/histogram.",
                capability="evf_live_view",
            )
        frame = cam.capture_evf_frame(include_histogram=True)
        out: dict[str, Any] = {
            "zoom": frame.zoom,
            "coordinate_system": list(frame.coordinate_system) if frame.coordinate_system else None,
            "histogram": frame.histogram.to_dict() if frame.histogram is not None else None,
            "focus_score": None,
        }
        if imaging_status()["live_preview_ready"]:
            out["focus_score"] = score_evf_focus(frame.jpeg_bytes).to_dict()
        return out

    def _record_local_file(self, path: Path) -> None:
        import hashlib

        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        self._record_files(
            [DownloadedFile(filename=path.name, path=str(path), size_bytes=path.stat().st_size, sha256=h.hexdigest())]
        )

    def ir_shoot_and_prep(self, body: dict[str, Any]) -> dict[str, Any]:
        """Shoot a RAW frame to Host and immediately run IR RAW prep + preview."""
        self._require_no_active_job()
        cam = self._require_session()
        preset = str(body.get("preset", "720nm_classic"))
        output_format = str(body.get("output_format", "tiff16"))
        subdir = str(body.get("subdir", "ir_prep"))
        out_dir = self._resolve_capture_subdir(subdir)
        res = cam.shoot(
            save_to="host",
            download_dir=out_dir,
            mode=str(body.get("mode", "press_shutter_no_af")),
        )
        self._record_files(res.files)
        raw_files = [Path(f.path) for f in res.files if Path(f.path).suffix.lower() in (".cr3", ".cr2", ".dng")]
        if not raw_files:
            raise RefusalError(
                "Camera did not transfer a .CR3/.CR2 RAW file (check camera Image Quality includes RAW).",
                capability="ir_raw_file",
            )
        src_raw = raw_files[0]
        ext_map = {"tiff16": ".tif", "jpeg": ".jpg", "png": ".png"}
        out_file = out_dir / f"{src_raw.stem}_{preset}{ext_map.get(output_format, '.tif')}"
        prep_res = prep_ir_raw(src_raw, out_file, preset=preset, output_format=output_format)
        self._record_local_file(Path(prep_res.output_path))
        preview_res = None
        if output_format == "tiff16":
            prev_file = out_dir / f"{src_raw.stem}_{preset}_preview.jpg"
            preview_res = prep_ir_raw(src_raw, prev_file, preset=preset, output_format="jpeg")
            self._record_local_file(Path(preview_res.output_path))
        self._emit_event({"type": "capture", "capture": res.to_dict()})
        return {
            "capture": res.to_dict(),
            "prep": prep_res.to_dict(),
            "preview": preview_res.to_dict() if preview_res else None,
            "recent_captures": list(self._recent_captures[:24]),
        }

    def ir_batch_prep(self, body: dict[str, Any]) -> dict[str, Any]:
        in_dir = self._resolve_capture_subdir(str(body.get("input_subdir", "single")))
        out_dir = self._resolve_capture_subdir(str(body.get("output_subdir", "ir_prepped")))
        preset = str(body.get("preset", "720nm_classic"))
        output_format = str(body.get("output_format", "tiff16"))
        results = batch_prep_ir_folder(in_dir, out_dir, preset=preset, output_format=output_format)
        for r in results:
            self._record_local_file(Path(r.output_path))
        return {
            "count": len(results),
            "results": [r.to_dict() for r in results],
            "recent_captures": list(self._recent_captures[:24]),
        }

    def start_focus_sweep_job(self, body: dict[str, Any]) -> dict[str, Any]:
        cam = self._require_session()
        if not self._live_view_active:
            raise RefusalError("Start Live View before running an automated focus sweep.", capability="evf_live_view")
        steps = int(body.get("steps", 9))
        direction = str(body.get("direction", "far"))
        speed = int(body.get("speed", 2))
        pulses = int(body.get("pulses_per_step", 2))
        settle_s = float(body.get("settle_s", 0.25))

        def _run(job: _JobState) -> dict[str, Any]:
            def _prog(cur: int, tot: int, pt: Any) -> None:
                job.current = cur
                job.total = tot
                job.detail = f"Step {cur}/{tot}: sharpness={pt.score.tenengrad}"
                self._emit_event({"type": "job_update", "job": job.to_dict()})

            res = run_focus_sweep(
                cam,
                steps=steps,
                direction=direction,
                speed=speed,
                pulses_per_step=pulses,
                settle_s=settle_s,
                on_progress=_prog,
                cancel_event=job.cancel_event,
            )
            return res.to_dict()

        return self._launch_job("focus_sweep", steps, _run)

    def find_flat_exposure_action(self, body: dict[str, Any]) -> dict[str, Any]:
        self._require_no_active_job()
        cam = self._require_session()
        if not self._live_view_active:
            raise RefusalError("Start Live View before running Auto Flat Exposure.", capability="evf_live_view")
        target_pct = float(body.get("target_median_pct", 45.0))
        tol_pct = float(body.get("tolerance_pct", 6.0))
        res = find_flat_exposure(cam, target_median_pct=target_pct, tolerance_pct=tol_pct)
        return {"flat_exposure": res.to_dict()}

    def start_astro_sequence_job(self, body: dict[str, Any]) -> dict[str, Any]:
        cam = self._require_session()
        session_name = str(body.get("session_name", "session_1")).strip() or "session_1"
        frame_type = str(body.get("frame_type", "lights")).lower().strip()
        if frame_type not in ("lights", "darks", "flats", "biases"):
            raise RefusalError(
                f"frame_type must be lights, darks, flats, or biases (got '{frame_type}').",
                capability="astro_frame_type",
                requested=frame_type,
                allowed=["lights", "darks", "flats", "biases"],
            )
        frames = int(body.get("frames", 5))
        interval_s = float(body.get("interval_s", 1.0))
        raw_bulb = body.get("bulb_duration_s")
        bulb_s = float(raw_bulb) if raw_bulb not in (None, "", 0, "0") else None
        out_dir = self._resolve_capture_subdir(f"astro/{session_name}/{frame_type}")
        plan = IntervalPlan(
            frames=frames,
            interval_s=interval_s,
            save_to="host",
            download_dir=out_dir,
            mode=str(body.get("mode", "press_shutter_no_af")),
            bulb_duration_s=bulb_s,
            frame_type=frame_type,
            filename_prefix=f"{frame_type[:-1]}_",
            write_manifest=True,
        )

        def _run(job: _JobState) -> dict[str, Any]:
            def _prog(cur: int, tot: int) -> None:
                job.current = cur
                job.total = tot
                job.detail = f"Astro {frame_type}: frame {cur}/{tot}"
                self._emit_event({"type": "job_update", "job": job.to_dict()})

            res = run_intervalometer(cam, plan, on_progress=_prog, cancel_event=job.cancel_event)
            for cap in res.captures:
                self._record_files(cap.files)
            return res.to_dict()

        return self._launch_job(f"astro_{frame_type}", frames, _run)

    def astro_calibrate_session(self, body: dict[str, Any]) -> dict[str, Any]:
        session_name = str(body.get("session_name", "session_1")).strip() or "session_1"
        base_dir = self._resolve_capture_subdir(f"astro/{session_name}")
        lights_dir = base_dir / "lights"
        darks_dir = base_dir / "darks" if (base_dir / "darks").is_dir() else None
        flats_dir = base_dir / "flats" if (base_dir / "flats").is_dir() else None
        biases_dir = base_dir / "biases" if (base_dir / "biases").is_dir() else None
        out_dir = base_dir / "calibrated"
        model = self._session.descriptor.model if self._session is not None else "Canon EOS"
        res = calibrate_astro_session(
            lights_dir,
            out_dir,
            darks_dir=darks_dir,
            flats_dir=flats_dir,
            biases_dir=biases_dir,
            camera_model=model,
        )
        if res.preview_path:
            self._record_local_file(Path(res.preview_path))
        return {"calibration": res.to_dict(), "recent_captures": list(self._recent_captures[:24])}

    # --- Workflows (Async Background Jobs with Cooperative Cancel) ---

    def generate_brackets(self, body: dict[str, Any]) -> dict[str, Any]:
        cam = self._require_session()
        steps = generate_ev_brackets(
            cam,
            count=int(body.get("count", 3)),
            stops_step=float(body.get("stops_step", 1.0)),
            vary=str(body.get("vary", "shutter_speed")),
            frames_per_bracket=int(body.get("frames_per_bracket", 1)),
        )
        return {"steps": [s.to_dict() for s in steps]}

    def _parse_bracket_plan(self, body: dict[str, Any]) -> BracketPlan:
        raw_steps = body.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            raise RefusalError("'steps' must be a non-empty list.", capability="brackets")
        steps = tuple(
            BracketStep(
                name=str(s.get("name", f"Bracket {i + 1}")),
                iso=s.get("iso") if s.get("iso") not in ("", None) else None,
                aperture=s.get("aperture") if s.get("aperture") not in ("", None) else None,
                shutter_speed=s.get("shutter_speed") if s.get("shutter_speed") not in ("", None) else None,
                frames=int(s.get("frames", 1)),
                delay_s=float(s.get("delay_s", 0.0)),
            )
            for i, s in enumerate(raw_steps)
        )
        save_to = str(body.get("save_to", "host"))
        out_dir = (
            self._resolve_capture_subdir(body.get("subdir") or "brackets")
            if save_to in ("host", "both")
            else None
        )
        return BracketPlan(
            steps=steps,
            save_to=save_to,
            download_dir=out_dir,
            mode=str(body.get("mode", "press_shutter_no_af")),
            verify_settings=bool(body.get("verify_settings", True)),
            restore_exposure=bool(body.get("restore_exposure", True)),
            write_manifest=True,
        )

    def validate_brackets(self, body: dict[str, Any]) -> dict[str, Any]:
        cam = self._require_session()
        plan = self._parse_bracket_plan(body)
        items = validate_bracket_plan(cam, plan)
        return {
            "all_valid": all(i.valid for i in items),
            "results": [i.to_dict() for i in items],
        }

    def _launch_job(
        self,
        kind: str,
        total: int,
        runner: Any,
    ) -> dict[str, Any]:
        with self._lock:
            self._require_no_active_job()
            self._job_counter += 1
            job = _JobState(job_id=f"{kind}_{self._job_counter}", kind=kind, total=total)
            self._active_job = job
            self._job_history.insert(0, job)
            self._job_history = self._job_history[:20]

        def _worker() -> None:
            try:
                res = runner(job)
                job.result = res
                job.status = "cancelled" if res.get("cancelled") else "completed"
            except BridgeError as exc:
                job.error = exc.to_dict()
                job.status = "error"
            except Exception as exc:
                job.error = {"error_type": type(exc).__name__, "message": str(exc)}
                job.status = "error"
            finally:
                job.finished_at = utc_now_iso()
                self._emit_event({"type": "job_update", "job": job.to_dict()})

        t = threading.Thread(target=_worker, name=f"edsdk-web-{job.job_id}", daemon=True)
        t.start()
        self._emit_event({"type": "job_update", "job": job.to_dict()})
        return {"job": job.to_dict()}

    def start_bracket_job(self, body: dict[str, Any]) -> dict[str, Any]:
        cam = self._require_session()
        plan = self._parse_bracket_plan(body)
        # Preflight synchronously so invalid plans return an immediate 400 refusal!
        validation = validate_bracket_plan(cam, plan)
        invalid = [v for v in validation if not v.valid]
        if invalid:
            raise RefusalError(
                f"Bracket preflight failed for {len(invalid)} step(s).",
                capability="bracket_preflight",
                details={"validation": [v.to_dict() for v in validation]},
            )

        def _run(job: _JobState) -> dict[str, Any]:
            def _prog(cur: int, tot: int, label: str) -> None:
                job.current = cur
                job.total = tot
                job.detail = label
                self._emit_event({"type": "job_update", "job": job.to_dict()})

            res = run_bracket_sequence(cam, plan, on_progress=_prog, cancel_event=job.cancel_event)
            for cap in res.captures:
                self._record_files(cap.files)
            return res.to_dict()

        return self._launch_job("brackets", len(plan.steps), _run)

    def start_focus_stack_job(self, body: dict[str, Any]) -> dict[str, Any]:
        cam = self._require_session()
        save_to = str(body.get("save_to", "host"))
        out_dir = (
            self._resolve_capture_subdir(body.get("subdir") or "focus_stack")
            if save_to in ("host", "both")
            else None
        )
        plan = FocusStackPlan(
            steps=int(body.get("steps", 5)),
            direction=str(body.get("direction", "near")),
            speed=int(body.get("speed", 2)),
            pulses_per_step=int(body.get("pulses_per_step", 2)),
            settle_s=float(body.get("settle_s", 0.35)),
            evf_warmup_s=float(body.get("evf_warmup_s", 0.5)),
            reset_focus=bool(body.get("reset_focus", True)),
            force_single_drive=bool(body.get("force_single_drive", True)),
            save_to=save_to,
            download_dir=out_dir,
            mode=str(body.get("mode", "press_shutter_no_af")),
        )

        def _run(job: _JobState) -> dict[str, Any]:
            was_lv = self._live_view_active
            with self._lock:
                self._live_view_active = True
            try:
                def _prog(cur: int, tot: int) -> None:
                    job.current = cur
                    job.total = tot
                    job.detail = f"Focus step {cur}/{tot}"
                    self._emit_event({"type": "job_update", "job": job.to_dict()})

                res = run_focus_stack(cam, plan, on_progress=_prog, cancel_event=job.cancel_event)
                for cap in res.captures:
                    self._record_files(cap.files)
                return res.to_dict()
            finally:
                with self._lock:
                    self._live_view_active = False
                if was_lv and cam.is_open:
                    try:
                        cam.start_live_view(self._live_view_output)
                        with self._lock:
                            self._live_view_active = True
                    except Exception:
                        pass

        return self._launch_job("focus_stack", plan.steps, _run)

    def start_interval_job(self, body: dict[str, Any]) -> dict[str, Any]:
        cam = self._require_session()
        save_to = str(body.get("save_to", "host"))
        out_dir = (
            self._resolve_capture_subdir(body.get("subdir") or "timelapse")
            if save_to in ("host", "both")
            else None
        )
        plan = IntervalPlan(
            frames=int(body.get("frames", 5)),
            interval_s=float(body.get("interval_s", 2.0)),
            save_to=save_to,
            download_dir=out_dir,
            mode=str(body.get("mode", "press_shutter_no_af")),
            keep_alive_every=int(body.get("keep_alive_every", 5)),
        )

        def _run(job: _JobState) -> dict[str, Any]:
            def _prog(cur: int, tot: int) -> None:
                job.current = cur
                job.total = tot
                job.detail = f"Frame {cur}/{tot}"
                self._emit_event({"type": "job_update", "job": job.to_dict()})

            res = run_intervalometer(cam, plan, on_progress=_prog, cancel_event=job.cancel_event)
            for cap in res.captures:
                self._record_files(cap.files)
            return res.to_dict()

        return self._launch_job("intervalometer", plan.frames, _run)

    def get_job_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active_job": self._active_job.to_dict() if self._active_job else None,
                "history": [j.to_dict() for j in self._job_history[:10]],
            }

    def cancel_job(self) -> dict[str, Any]:
        with self._lock:
            if self._active_job is None or self._active_job.status != "running":
                return {"cancelled": False, "reason": "no running job"}
            self._active_job.cancel_event.set()
            return {"cancelled": True, "job_id": self._active_job.job_id}

    # --- Agent ToolRegistry Explorer ---

    def list_tools(self) -> dict[str, Any]:
        return {"tools": self._registry.list_tools(include_mutating=True)}

    def dispatch_tool(self, body: dict[str, Any]) -> dict[str, Any]:
        name = str(body.get("tool", ""))
        args = body.get("arguments") or {}
        allow_mutating = bool(body.get("allow_mutating", False))
        # Temporarily note: ToolRegistry opens its own session on manager if needed;
        # avoid session contention while a camera session is held open.
        if self._session is not None and self._session.is_open and name != "list_cameras":
            raise RefusalError(
                "Disconnect the interactive web session before running ToolRegistry standalone dispatch, "
                "or call the interactive /api/* endpoints directly.",
                capability="tool_session_exclusivity",
            )
        return self._registry.dispatch(name, args, allow_mutating=allow_mutating)

    def shutdown(self) -> None:
        self._reconnect_stop.set()
        if self._reconnect_thread is not None and self._reconnect_thread.is_alive():
            self._reconnect_thread.join(timeout=2.0)
        with self._lock:
            if self._active_job is not None and self._active_job.status == "running":
                self._active_job.cancel_event.set()
        try:
            self.disconnect()
        except Exception:
            pass


class BridgeHttpServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        controller: BridgeWebController,
    ) -> None:
        self.controller = controller
        super().__init__(server_address, _BridgeRequestHandler)


class _BridgeRequestHandler(BaseHTTPRequestHandler):
    server: BridgeHttpServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return None  # Keep stdout clean for scripts/tests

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

    def _handle_api_call(self, fn: Any) -> None:
        try:
            data = fn()
            self._send_json({"ok": True, **data})
        except RefusalError as exc:
            self._send_json({"ok": False, "error": exc.to_dict()}, status=HTTPStatus.BAD_REQUEST)
        except EdSdkError as exc:
            if exc.code in self.server.controller._DISCONNECT_ERROR_CODES:
                self.server.controller._force_cleanup_dead_session("comm_disconnected")
            self._send_json({"ok": False, "error": exc.to_dict()}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        except BridgeError as exc:
            self._send_json({"ok": False, "error": exc.to_dict()}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        except (KeyError, ValueError, json.JSONDecodeError) as exc:
            self._send_json(
                {"ok": False, "error": {"error_type": "invalid_request", "message": str(exc)}},
                status=HTTPStatus.BAD_REQUEST,
            )

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        ctrl = self.server.controller

        if path == "/" or path == "/index.html":
            html_file = STATIC_DIR / "index.html"
            self._send_bytes(html_file.read_bytes(), "text/html; charset=utf-8")
            return
        if path.startswith("/static/"):
            rel = path.removeprefix("/static/")
            candidate = (STATIC_DIR / rel).resolve()
            try:
                candidate.relative_to(STATIC_DIR.resolve())
            except ValueError:
                self._send_json({"ok": False, "error": {"message": "forbidden"}}, HTTPStatus.FORBIDDEN)
                return
            if not candidate.is_file():
                self._send_json({"ok": False, "error": {"message": "not found"}}, HTTPStatus.NOT_FOUND)
                return
            ctype, _ = mimetypes.guess_type(str(candidate))
            self._send_bytes(candidate.read_bytes(), ctype or "application/octet-stream")
            return

        if path.startswith("/api/"):
            q_tok = qs.get("token", [None])[0]
            if not ctrl.check_auth(self.headers.get("Authorization"), q_tok):
                self._send_json(
                    {"ok": False, "error": {"error_type": "unauthorized", "message": "Missing or invalid node bearer token."}},
                    HTTPStatus.UNAUTHORIZED,
                )
                return

        if path == "/api/node/info":
            self._handle_api_call(ctrl.node_info)
        elif path == "/api/status":
            self._handle_api_call(ctrl.status)
        elif path == "/api/cameras":
            self._handle_api_call(ctrl.list_cameras)
        elif path == "/api/card/files":
            self._handle_api_call(ctrl.list_card_files)
        elif path == "/api/jobs":
            self._handle_api_call(ctrl.get_job_status)
        elif path == "/api/tools":
            self._handle_api_call(ctrl.list_tools)
        elif path == "/api/liveview/metrics":
            self._handle_api_call(ctrl.live_view_metrics)
        elif path == "/api/liveview/frame":
            try:
                jpeg = ctrl.grab_evf_jpeg()
                self._send_bytes(jpeg, "image/jpeg")
            except BridgeError as exc:
                self._send_json({"ok": False, "error": exc.to_dict()}, HTTPStatus.BAD_REQUEST)
        elif path == "/api/liveview/stream":
            try:
                fps = float(qs.get("fps", ["20"])[0])
            except ValueError:
                fps = 20.0
            self._stream_mjpeg(target_fps=fps)
        elif path == "/api/events":
            self._stream_sse()
        elif path == "/api/captures/file":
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
        qs = urllib.parse.parse_qs(parsed.query)
        ctrl = self.server.controller

        if path.startswith("/api/"):
            q_tok = qs.get("token", [None])[0]
            if not ctrl.check_auth(self.headers.get("Authorization"), q_tok):
                self._send_json(
                    {"ok": False, "error": {"error_type": "unauthorized", "message": "Missing or invalid node bearer token."}},
                    HTTPStatus.UNAUTHORIZED,
                )
                return

        if path == "/api/cameras/connect":
            self._handle_api_call(lambda: ctrl.connect(int(self._read_json_body().get("index", 0))))
        elif path == "/api/cameras/disconnect":
            self._handle_api_call(ctrl.disconnect)
        elif path == "/api/exposure":
            self._handle_api_call(lambda: ctrl.set_exposure(self._read_json_body()))
        elif path == "/api/white-balance":
            self._handle_api_call(lambda: ctrl.set_white_balance(self._read_json_body()))
        elif path == "/api/liveview/start":
            def _start_lv() -> dict[str, Any]:
                body = self._read_json_body()
                return ctrl.start_live_view(
                    str(body.get("output", "pc")),
                    fallback_pc=bool(body.get("fallback_pc", False)),
                )

            self._handle_api_call(_start_lv)
        elif path == "/api/liveview/stop":
            self._handle_api_call(ctrl.stop_live_view)
        elif path == "/api/liveview/zoom":
            self._handle_api_call(lambda: ctrl.set_live_view_zoom(self._read_json_body()))
        elif path == "/api/liveview/preview-mode":
            self._handle_api_call(lambda: ctrl.set_live_view_preview_mode(self._read_json_body()))
        elif path == "/api/imaging/ir/shoot-prep":
            self._handle_api_call(lambda: ctrl.ir_shoot_and_prep(self._read_json_body()))
        elif path == "/api/imaging/ir/batch":
            self._handle_api_call(lambda: ctrl.ir_batch_prep(self._read_json_body()))
        elif path == "/api/imaging/focus-sweep":
            self._handle_api_call(lambda: ctrl.start_focus_sweep_job(self._read_json_body()))
        elif path == "/api/imaging/astro/find-flat":
            self._handle_api_call(lambda: ctrl.find_flat_exposure_action(self._read_json_body()))
        elif path == "/api/imaging/astro/sequence":
            self._handle_api_call(lambda: ctrl.start_astro_sequence_job(self._read_json_body()))
        elif path == "/api/imaging/astro/calibrate":
            self._handle_api_call(lambda: ctrl.astro_calibrate_session(self._read_json_body()))
        elif path == "/api/focus/drive":
            self._handle_api_call(lambda: ctrl.drive_focus(self._read_json_body()))
        elif path == "/api/focus/seek":
            self._handle_api_call(lambda: ctrl.seek_focus(self._read_json_body()))
        elif path == "/api/focus/mark":
            self._handle_api_call(lambda: ctrl.mark_focus(self._read_json_body()))
        elif path == "/api/focus/af":
            self._handle_api_call(ctrl.autofocus)
        elif path == "/api/focus/point":
            self._handle_api_call(lambda: ctrl.set_af_point(self._read_json_body()))
        elif path == "/api/capture/shoot":
            self._handle_api_call(lambda: ctrl.shoot(self._read_json_body()))
        elif path == "/api/capture/bulb":
            self._handle_api_call(lambda: ctrl.bulb_shoot(self._read_json_body()))
        elif path == "/api/captures/ack-delete":
            self._handle_api_call(lambda: ctrl.ack_delete_capture(self._read_json_body()))
        elif path == "/api/card/download":
            self._handle_api_call(lambda: ctrl.download_card_files(self._read_json_body()))
        elif path == "/api/workflows/brackets/generate":
            self._handle_api_call(lambda: ctrl.generate_brackets(self._read_json_body()))
        elif path == "/api/workflows/brackets/validate":
            self._handle_api_call(lambda: ctrl.validate_brackets(self._read_json_body()))
        elif path == "/api/workflows/brackets/run":
            self._handle_api_call(lambda: ctrl.start_bracket_job(self._read_json_body()))
        elif path == "/api/workflows/focus-stack/run":
            self._handle_api_call(lambda: ctrl.start_focus_stack_job(self._read_json_body()))
        elif path == "/api/workflows/interval/run":
            self._handle_api_call(lambda: ctrl.start_interval_job(self._read_json_body()))
        elif path == "/api/jobs/cancel":
            self._handle_api_call(ctrl.cancel_job)
        elif path == "/api/tools/dispatch":
            self._handle_api_call(lambda: ctrl.dispatch_tool(self._read_json_body()))
        else:
            self._send_json({"ok": False, "error": {"message": f"unknown route '{path}'"}}, HTTPStatus.NOT_FOUND)

    def _stream_mjpeg(self, *, target_fps: float = 20.0) -> None:
        ctrl = self.server.controller
        boundary = b"edsdkframe"
        fps_clamped = max(1.0, min(30.0, float(target_fps)))
        frame_interval = 1.0 / fps_clamped
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={boundary.decode()}")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        last_seq = 0
        last_sent = 0.0
        try:
            while ctrl._live_view_active:
                res = ctrl.wait_next_evf_jpeg(last_seq, timeout=1.0)
                if res is None:
                    continue
                seq, jpeg = res
                now = time.monotonic()
                if last_sent > 0.0 and (now - last_sent) < frame_interval * 0.92:
                    # Drop intermediate frames smoothly to honor requested target_fps
                    last_seq = seq
                    continue
                last_seq = seq
                last_sent = now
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
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def _stream_sse(self) -> None:
        ctrl = self.server.controller
        q, history = ctrl.subscribe_sse()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            for item in history:
                self.wfile.write(f"data: {json.dumps(item)}\n\n".encode())
            self.wfile.flush()
            while True:
                try:
                    item = q.get(timeout=15.0)
                    self.wfile.write(f"data: {json.dumps(item)}\n\n".encode())
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            ctrl.unsubscribe_sse(q)


def create_web_server(
    manager: CameraManager,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    capture_root: str | Path = "captures",
    node_name: str | None = None,
    auth_token: str | None = None,
    auto_reconnect_camera: int | None = None,
) -> BridgeHttpServer:
    """Create a configured, zero-dependency BridgeHttpServer (call `.serve_forever()`)."""
    controller = BridgeWebController(
        manager,
        capture_root=capture_root,
        node_name=node_name,
        auth_token=auth_token,
        auto_reconnect_camera=auto_reconnect_camera,
    )
    return BridgeHttpServer((host, port), controller)
