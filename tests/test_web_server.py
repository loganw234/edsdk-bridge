"""Automated HTTP, MJPEG Live View, workflow, and security tests for edsdk_bridge.web."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from edsdk_bridge import CameraManager
from edsdk_bridge.testing import FakeEdSdkLibrary, make_r8_profile, make_r10_profile
from edsdk_bridge.web import create_web_server


def _http_json(
    base: str,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _wait_for_job(base: str, timeout_s: float = 5.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        rc, payload = _http_json(base, "GET", "/api/jobs")
        assert rc == 200
        job = payload["active_job"]
        if job is not None and job["status"] != "running":
            return job
        time.sleep(0.03)
    raise AssertionError("Timed out waiting for background web workflow job")


def test_web_server_end_to_end_liveview_capture_workflows_and_zero_leaks(tmp_path: Path) -> None:
    sdk = FakeEdSdkLibrary([make_r8_profile(), make_r10_profile()])
    with CameraManager.from_fake(sdk) as mgr:
        server = create_web_server(mgr, host="127.0.0.1", port=0, capture_root=tmp_path)
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # 1. Static UI files + path traversal refusal
            with urllib.request.urlopen(f"{base}/", timeout=5) as r:
                assert r.status == 200
                assert b"edsdk-bridge" in r.read()
            with urllib.request.urlopen(f"{base}/static/app.js", timeout=5) as r:
                assert r.status == 200
            rc_trav, _ = _http_json(base, "GET", "/static/../server.py")
            assert rc_trav in (403, 404)

            # 2. Discovery + Connect + Status
            rc, cams = _http_json(base, "GET", "/api/cameras")
            assert rc == 200 and len(cams["cameras"]) == 2

            rc, conn = _http_json(base, "POST", "/api/cameras/connect", {"index": 1})
            assert rc == 200 and conn["connected"] is True
            assert conn["snapshot"]["info"]["model"] == "Canon EOS R10"

            # 3. Exposure update + refusal on invalid ISO
            rc, exp = _http_json(base, "POST", "/api/exposure", {"iso": "400", "shutter_speed": "1/125"})
            assert rc == 200 and exp["exposure"]["iso"] == "400"

            rc, bad_exp = _http_json(base, "POST", "/api/exposure", {"iso": "137"})
            assert rc == 400 and bad_exp["ok"] is False and bad_exp["error"]["error_type"] == "refusal"

            # 4. Live View single frame + MJPEG stream + focus jog + AF point
            rc, lv = _http_json(base, "POST", "/api/liveview/start", {"output": "pc"})
            assert rc == 200 and lv["live_view_active"] is True

            with urllib.request.urlopen(f"{base}/api/liveview/frame", timeout=5) as r:
                frame_bytes = r.read()
                assert frame_bytes.startswith(b"\xff\xd8") and frame_bytes.endswith(b"\xff\xd9")

            with urllib.request.urlopen(f"{base}/api/liveview/stream", timeout=5) as r:
                assert "multipart/x-mixed-replace" in r.headers.get("Content-Type", "")
                chunk = r.read(128)
                assert b"--edsdkframe" in chunk and b"image/jpeg" in chunk

            rc, drv = _http_json(base, "POST", "/api/focus/drive", {"direction": "far", "speed": 2, "steps": 2})
            assert rc == 200
            assert sdk.camera_state(1).focus_position == 4
            assert drv["focus"]["position"] == 8  # 2 steps * weight 4
            assert drv["focus"]["absolute_encoder"] is False

            # Mark A at +8, seek to +29 (delta +21 -> 1*16 + 1*4 + 1*1 = 3 pulses), mark B, verify span
            rc, mk_a = _http_json(base, "POST", "/api/focus/mark", {"action": "set_a"})
            assert rc == 200 and mk_a["focus"]["mark_a"] == 8
            rc, sk = _http_json(base, "POST", "/api/focus/seek", {"target": 29, "max_speed": 3})
            assert rc == 200 and sk["moved"] == 21 and sk["pulses"] == 3 and sk["focus"]["position"] == 29
            rc, mk_b = _http_json(base, "POST", "/api/focus/mark", {"action": "set_b"})
            assert rc == 200 and mk_b["focus"]["mark_b"] == 29 and mk_b["focus"]["span_ab"] == 21
            rc, mk_z = _http_json(base, "POST", "/api/focus/mark", {"action": "zero"})
            assert rc == 200 and mk_z["focus"]["position"] == 0 and mk_z["focus"]["mark_a"] == -21
            rc, bad_sk = _http_json(base, "POST", "/api/focus/seek", {"target": 999})
            assert rc == 400 and bad_sk["ok"] is False

            rc, _ = _http_json(base, "POST", "/api/focus/point", {"x": 500, "y": 500})
            assert rc == 200
            rc, _ = _http_json(base, "POST", "/api/liveview/stop", {})
            assert rc == 200

            # 5. Single Host shoot + capture file download + subdir traversal refusal
            rc, bad_dir = _http_json(base, "POST", "/api/capture/shoot", {"save_to": "host", "subdir": "../../escape"})
            assert rc == 400 and bad_dir["ok"] is False

            rc, shot = _http_json(base, "POST", "/api/capture/shoot", {"save_to": "host", "subdir": "shots"})
            assert rc == 200 and len(shot["capture"]["files"]) == 1
            file_key = shot["recent_captures"][0]["key"]
            with urllib.request.urlopen(f"{base}/api/captures/file?key={file_key}", timeout=5) as r:
                assert r.status == 200 and r.read().startswith(b"FAKE-CR3-Canon EOS R10")

            # 6. EV Bracket generate + validate + async run
            rc, gen = _http_json(base, "POST", "/api/workflows/brackets/generate", {"count": 3, "stops_step": 1.0})
            assert rc == 200 and len(gen["steps"]) == 3

            rc, val = _http_json(base, "POST", "/api/workflows/brackets/validate", {"steps": gen["steps"]})
            assert rc == 200 and val["all_valid"] is True

            rc, started = _http_json(base, "POST", "/api/workflows/brackets/run", {"steps": gen["steps"]})
            assert rc == 200
            job = _wait_for_job(base)
            assert job["status"] == "completed"
            assert job["result"]["completed_steps"] == 3

            # 7. Focus stack async run with exact pulse reversal
            sdk.camera_state(1).focus_position = 0
            rc, _ = _http_json(
                base,
                "POST",
                "/api/workflows/focus-stack/run",
                {"steps": 3, "direction": "near", "speed": 2, "pulses_per_step": 2, "settle_s": 0.0, "evf_warmup_s": 0.0},
            )
            assert rc == 200
            fs_job = _wait_for_job(base)
            assert fs_job["status"] == "completed"
            assert fs_job["result"]["focus_reset"] is True
            assert sdk.camera_state(1).focus_position == 0

            # 8. Tools schema list + clean disconnect
            rc, tools = _http_json(base, "GET", "/api/tools")
            assert rc == 200 and len(tools["tools"]) >= 8

            rc, disc = _http_json(base, "POST", "/api/cameras/disconnect", {})
            assert rc == 200 and disc["connected"] is False
        finally:
            server.controller.shutdown()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    assert sdk.leaked_handles() == {}
    assert sdk.double_releases == []
