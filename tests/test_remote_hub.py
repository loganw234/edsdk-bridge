"""Tests for Pi Zero 2 W thin node endpoints, UDP discovery, and Multi-Camera Hub."""

from __future__ import annotations

import hashlib
import http.client
import json
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from edsdk_bridge.camera import CameraManager
from edsdk_bridge.cli import build_parser
from edsdk_bridge.remote import NodeBeaconBroadcaster, create_hub_server, discover_lan_nodes
from edsdk_bridge.testing import FakeEdSdkLibrary, make_r8_profile, make_r100_ir_mod_profile
from edsdk_bridge.web import create_web_server


def _http_json(
    base_url: str,
    path: str,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req_headers = dict(headers or {})
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw)


def _start_server_thread(server: Any) -> tuple[str, threading.Thread]:
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return f"http://127.0.0.1:{port}", t


def test_node_info_auth_and_ack_delete(tmp_path: Path) -> None:
    fake = FakeEdSdkLibrary([make_r8_profile()])
    token = "pi-zero-secret-token"
    node_cap_dir = tmp_path / "node_caps"
    with CameraManager.from_fake(fake) as mgr:
        server = create_web_server(
            mgr,
            host="127.0.0.1",
            port=0,
            capture_root=node_cap_dir,
            node_name="pi-cam1",
            auth_token=token,
        )
        assert server.controller.node_name == "pi-cam1"
        base_url, thread = _start_server_thread(server)
        try:
            # Unauthenticated request rejected with 401
            code, err = _http_json(base_url, "/api/node/info")
            assert code == 401
            assert err["ok"] is False

            # Bearer header accepted
            auth_hdr = {"Authorization": f"Bearer {token}"}
            code, info = _http_json(base_url, "/api/node/info", headers=auth_hdr)
            assert code == 200
            assert info["ok"] is True
            assert info["node_name"] == "pi-cam1"
            assert info["auth_required"] is True
            assert info["connected"] is False
            assert info["disk_free_bytes"] > 0

            # Query param token also accepted (needed for browser <img>/EventSource streams)
            code_q, info_q = _http_json(base_url, f"/api/node/info?token={token}")
            assert code_q == 200
            assert info_q["node_name"] == "pi-cam1"

            # Connect + shoot one host frame
            code, conn = _http_json(base_url, "/api/cameras/connect", "POST", {"index": 0}, headers=auth_hdr)
            assert code == 200 and conn["ok"] is True

            code, shot = _http_json(
                base_url,
                "/api/capture/shoot",
                "POST",
                {"save_to": "host", "mode": "press_shutter_no_af", "subdir": "buf"},
                headers=auth_hdr,
            )
            assert code == 200 and shot["ok"] is True
            cap_file = shot["recent_captures"][0]
            file_key = cap_file["key"]
            file_sha = cap_file["sha256"]
            file_path = Path(cap_file["path"])
            assert file_path.is_file()

            # Wrong SHA-256 must be refused and file must remain intact
            code, bad_del = _http_json(
                base_url,
                "/api/captures/ack-delete",
                "POST",
                {"key": file_key, "sha256": "0" * 64},
                headers=auth_hdr,
            )
            assert code == 400
            assert bad_del["ok"] is False
            assert file_path.is_file()

            # Matching SHA-256 deletes the node file cleanly
            code, ok_del = _http_json(
                base_url,
                "/api/captures/ack-delete",
                "POST",
                {"key": file_key, "sha256": file_sha},
                headers=auth_hdr,
            )
            assert code == 200
            assert ok_del["ok"] is True
            assert ok_del["deleted"] is True
            assert not file_path.exists()
        finally:
            server.shutdown()
            server.controller.shutdown()
            server.server_close()
            thread.join(timeout=2.0)

    assert fake.leaked_handles() == {}


def test_udp_beacon_discovery_loopback() -> None:
    # Reserve a free ephemeral UDP port on loopback
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", 0))
    beacon_port = probe.getsockname()[1]
    probe.close()

    def _fake_info() -> dict[str, Any]:
        return {
            "node_name": "pi-zero-astro",
            "hostname": "pi-zero-astro",
            "platform": "linux",
            "arch": "aarch64",
            "camera_model": "Canon EOS R100",
            "connected": True,
            "auth_required": True,
            "version": "1.0.0",
        }

    beacon = NodeBeaconBroadcaster(
        _fake_info,
        http_port=8765,
        beacon_port=beacon_port,
        interval_s=0.5,
        broadcast_addr="127.0.0.1",
    )
    beacon.start()
    try:
        found = discover_lan_nodes(timeout_s=1.2, beacon_port=beacon_port, bind_host="127.0.0.1")
    finally:
        beacon.stop()

    assert len(found) == 1
    assert found[0]["node_name"] == "pi-zero-astro"
    assert found[0]["camera_model"] == "Canon EOS R100"
    assert found[0]["url"] == "http://127.0.0.1:8765"
    assert found[0]["auth_required"] is True


def test_hub_multi_node_proxy_liveview_and_sync_shoot_prune(tmp_path: Path) -> None:
    fake1 = FakeEdSdkLibrary([make_r8_profile()])
    fake2 = FakeEdSdkLibrary([make_r100_ir_mod_profile()])
    node2_token = "r100-secret"

    with CameraManager.from_fake(fake1) as mgr1, CameraManager.from_fake(fake2) as mgr2:
        node1 = create_web_server(
            mgr1,
            host="127.0.0.1",
            port=0,
            capture_root=tmp_path / "node1_sd",
            node_name="pi-r8",
        )
        node2 = create_web_server(
            mgr2,
            host="127.0.0.1",
            port=0,
            capture_root=tmp_path / "node2_sd",
            node_name="pi-r100",
            auth_token=node2_token,
        )
        hub = create_hub_server(
            host="127.0.0.1",
            port=0,
            capture_root=tmp_path / "hub_archive",
        )

        node1.controller.connect(0)
        node2.controller.connect(0)

        url1, t1 = _start_server_thread(node1)
        url2, t2 = _start_server_thread(node2)
        hub_url, th = _start_server_thread(hub)

        try:
            # Verify Hub static UI assets load
            with urllib.request.urlopen(f"{hub_url}/", timeout=5.0) as resp:
                html = resp.read().decode("utf-8")
                assert resp.status == 200
                assert "edsdk-bridge Multi-Camera Hub" in html
            with urllib.request.urlopen(f"{hub_url}/static/app.js", timeout=5.0) as resp:
                assert resp.status == 200

            # Register both nodes
            code, r1 = _http_json(hub_url, "/hub/api/nodes/add", "POST", {"url": url1, "name": "pi-r8"})
            assert code == 200 and r1["node"]["node_id"] == "pi-r8"
            code, r2 = _http_json(
                hub_url,
                "/hub/api/nodes/add",
                "POST",
                {"url": url2, "name": "pi-r100", "token": node2_token},
            )
            assert code == 200 and r2["node"]["node_id"] == "pi-r100"

            # Poll fleet status — token must never be exposed in public response
            code, fleet = _http_json(hub_url, "/hub/api/nodes")
            assert code == 200 and fleet["ok"] is True
            assert len(fleet["nodes"]) == 2
            by_id = {n["node_id"]: n for n in fleet["nodes"]}
            assert by_id["pi-r8"]["online"] is True
            assert by_id["pi-r8"]["info"]["camera_model"] == "Canon EOS R8"
            assert by_id["pi-r100"]["online"] is True
            assert by_id["pi-r100"]["info"]["camera_model"] == "Canon EOS R100"
            assert by_id["pi-r100"]["has_token"] is True
            assert "token" not in by_id["pi-r100"]

            # Transparent reverse proxy to token-protected node Studio UI & MJPEG Live View
            with urllib.request.urlopen(f"{hub_url}/hub/node/pi-r100/", timeout=5.0) as resp:
                proxied_html = resp.read().decode("utf-8")
                assert resp.status == 200
                assert "static/app.js" in proxied_html

            code, lv_start = _http_json(
                hub_url,
                "/hub/node/pi-r100/api/liveview/start",
                "POST",
                {"output": "pc"},
            )
            assert code == 200 and lv_start["ok"] is True

            # Read initial chunk of proxied MJPEG stream
            parsed_hub = urllib.parse.urlparse(hub_url)
            conn = http.client.HTTPConnection(parsed_hub.hostname, parsed_hub.port, timeout=5.0)
            conn.request("GET", "/hub/node/pi-r100/api/liveview/stream")
            stream_resp = conn.getresponse()
            assert stream_resp.status == 200
            assert "multipart/x-mixed-replace" in (stream_resp.getheader("Content-Type") or "")
            chunk = stream_resp.read(256)
            assert b"--edsdkframe" in chunk
            assert b"image/jpeg" in chunk
            conn.close()

            code, lv_stop = _http_json(hub_url, "/hub/node/pi-r100/api/liveview/stop", "POST", {})
            assert code == 200 and lv_stop["ok"] is True

            # Synchronized multi-camera capture + SHA-256 verified pull + Pi SD prune
            code, sync = _http_json(
                hub_url,
                "/hub/api/fleet/shoot",
                "POST",
                {
                    "node_ids": ["pi-r8", "pi-r100"],
                    "save_to": "host",
                    "mode": "press_shutter_no_af",
                    "subdir": "sync_run",
                    "pull_to_hub": True,
                    "delete_from_node": True,
                },
            )
            assert code == 200
            assert sync["ok"] is True
            assert sync["all_ok"] is True
            assert sync["count"] == 2

            for res in sync["results"]:
                assert res["ok"] is True
                assert len(res["pulled"]) >= 1
                assert len(res["pruned_keys"]) == len(res["pulled"])
                for p_entry in res["pulled"]:
                    local_path = Path(p_entry["path"])
                    assert local_path.is_file()
                    # Verify Hub serves the pulled capture with matching SHA-256
                    qs = urllib.parse.urlencode({"key": p_entry["key"]})
                    with urllib.request.urlopen(f"{hub_url}/hub/api/captures/file?{qs}", timeout=5.0) as fresp:
                        raw_bytes = fresp.read()
                        assert hashlib.sha256(raw_bytes).hexdigest() == p_entry["sha256"]

            # Verify node SD capture directories were actually pruned!
            node1_files = [p for p in (tmp_path / "node1_sd").rglob("*") if p.is_file()]
            node2_files = [p for p in (tmp_path / "node2_sd").rglob("*") if p.is_file()]
            assert node1_files == []
            assert node2_files == []

            # Remove node cleanly
            code, rem = _http_json(hub_url, "/hub/api/nodes/remove", "POST", {"node_id": "pi-r8"})
            assert code == 200 and rem["removed"] == "pi-r8"
        finally:
            hub.shutdown()
            hub.server_close()
            node1.shutdown()
            node1.controller.shutdown()
            node1.server_close()
            node2.shutdown()
            node2.controller.shutdown()
            node2.server_close()
            th.join(timeout=2.0)
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)

    assert fake1.leaked_handles() == {}
    assert fake2.leaked_handles() == {}


def test_cli_node_and_hub_argument_parsing() -> None:
    parser = build_parser()
    node_args = parser.parse_args(
        ["node", "--name", "pi-cam1", "--port", "8765", "--token", "secret", "--auto-connect"]
    )
    assert node_args.command == "node"
    assert node_args.name == "pi-cam1"
    assert node_args.auto_connect is True
    assert node_args.token == "secret"

    hub_args = parser.parse_args(
        ["hub", "--port", "8770", "--node", "r8=http://pi-cam1.local:8765", "--with-local"]
    )
    assert hub_args.command == "hub"
    assert hub_args.with_local is True
    assert hub_args.node == ["r8=http://pi-cam1.local:8765"]


def test_hub_program_switcher_pc_small_and_optional_1080p_scaling(tmp_path: Path) -> None:
    import time

    from edsdk_bridge.web.server import BridgeWebController

    fake1 = FakeEdSdkLibrary([make_r8_profile()])
    fake2 = FakeEdSdkLibrary([make_r100_ir_mod_profile()])
    node2_token = "pc-node-secret"

    with CameraManager.from_fake(fake1) as mgr1, CameraManager.from_fake(fake2) as mgr2:
        node1 = create_web_server(
            mgr1,
            host="127.0.0.1",
            port=0,
            capture_root=tmp_path / "n1",
            node_name="pi-r8",
        )
        node2 = create_web_server(
            mgr2,
            host="127.0.0.1",
            port=0,
            capture_root=tmp_path / "n2",
            node_name="win-r100",
            auth_token=node2_token,
        )
        hub = create_hub_server(
            host="127.0.0.1",
            port=0,
            capture_root=tmp_path / "hub",
        )

        node1.controller.connect(0)
        node2.controller.connect(0)
        url1, t1 = _start_server_thread(node1)
        url2, t2 = _start_server_thread(node2)
        hub_url, th = _start_server_thread(hub)

        try:
            _http_json(hub_url, "/hub/api/nodes/add", "POST", {"url": url1, "name": "pi-r8"})
            _http_json(
                hub_url,
                "/hub/api/nodes/add",
                "POST",
                {"url": url2, "name": "win-r100", "token": node2_token},
            )

            # Before cutting to any camera, /hub/api/program/frame cleanly refuses
            code, err = _http_json(hub_url, "/hub/api/program/frame")
            assert code == 400 and err["ok"] is False

            # Cut Program to node 1 (pi-r8) — automatically starts Live View at full PC (96x64)
            code, sel1 = _http_json(
                hub_url,
                "/hub/api/program/select",
                "POST",
                {"node_id": "pi-r8", "auto_quality": True},
            )
            assert code == 200 and sel1["ok"] is True
            assert sel1["program"]["active_node_id"] == "pi-r8"
            assert sel1["program"]["cuts"] == 1

            # Grab native Program frame -> 96x64 valid JPEG
            with urllib.request.urlopen(f"{hub_url}/hub/api/program/frame", timeout=5.0) as resp:
                jpg1 = resp.read()
                assert resp.status == 200
                assert BridgeWebController._parse_jpeg_size(jpg1) == (96, 64)

            # Verify node_info now reports measured evf_width/evf_height & os_label
            code, info1 = _http_json(url1, "/api/node/info")
            assert code == 200
            assert info1["evf_width"] == 96 and info1["evf_height"] == 64
            assert info1["live_view_output"] == "pc"
            assert info1["os_label"] in ("Windows", "macOS", "Linux")

            # Verify persistent Program MJPEG stream works
            parsed_hub = urllib.parse.urlparse(hub_url)
            conn = http.client.HTTPConnection(parsed_hub.hostname, parsed_hub.port, timeout=5.0)
            conn.request("GET", "/hub/api/program/stream?fps=25")
            sresp = conn.getresponse()
            assert sresp.status == 200
            assert "multipart/x-mixed-replace; boundary=edsdkprogram" in (sresp.getheader("Content-Type") or "")
            chunk = sresp.read(256)
            assert b"--edsdkprogram" in chunk and b"image/jpeg" in chunk
            conn.close()

            # Hot-cut Program to token-protected node 2 (win-r100) with auto_quality=True
            code, sel2 = _http_json(
                hub_url,
                "/hub/api/program/select",
                "POST",
                {"node_id": "win-r100", "auto_quality": True},
            )
            assert code == 200 and sel2["program"]["active_node_id"] == "win-r100"
            assert sel2["program"]["cuts"] == 2

            # Give background standby demotion thread a brief moment to switch node 1 to pc_small
            for _ in range(20):
                _, i1 = _http_json(url1, "/api/node/info")
                if i1.get("live_view_output") == "pc_small":
                    break
                time.sleep(0.05)
            assert i1["live_view_output"] == "pc_small"

            # Verify node 1 now serves PC_Small (48x32) while active Program node 2 serves full PC (96x64)
            with urllib.request.urlopen(f"{url1}/api/liveview/frame", timeout=5.0) as resp:
                assert BridgeWebController._parse_jpeg_size(resp.read()) == (48, 32)
            with urllib.request.urlopen(f"{hub_url}/hub/api/program/frame", timeout=5.0) as resp:
                assert BridgeWebController._parse_jpeg_size(resp.read()) == (96, 64)

            # Optional 16:9 Hub-side scaling (runs when Pillow is installed; otherwise refuses cleanly)
            if sel2["program"]["scaling_ready"]:
                with urllib.request.urlopen(
                    f"{hub_url}/hub/api/program/frame?width=320&height=180&fit=cover",
                    timeout=5.0,
                ) as resp:
                    scaled_jpg = resp.read()
                    assert BridgeWebController._parse_jpeg_size(scaled_jpg) == (320, 180)
            else:
                code_sc, err_sc = _http_json(hub_url, "/hub/api/program/frame?width=320&height=180")
                assert code_sc == 400 and err_sc["ok"] is False

            # Cut Off Air cleanly
            code, off = _http_json(hub_url, "/hub/api/program/select", "POST", {"node_id": None})
            assert code == 200 and off["program"]["active_node_id"] is None
        finally:
            hub.shutdown()
            hub.server_close()
            node1.shutdown()
            node1.controller.shutdown()
            node1.server_close()
            node2.shutdown()
            node2.controller.shutdown()
            node2.server_close()
            th.join(timeout=2.0)
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)

    assert fake1.leaked_handles() == {}
    assert fake2.leaked_handles() == {}


def test_node_shutdown_cleanup_and_auto_reconnect(tmp_path: Path) -> None:
    import time

    from edsdk_bridge.models import CameraEvent

    fake = FakeEdSdkLibrary([make_r8_profile()])
    with CameraManager.from_fake(fake) as mgr:
        server = create_web_server(
            mgr,
            host="127.0.0.1",
            port=0,
            capture_root=tmp_path / "node_rec",
            node_name="pi-rec",
            auto_reconnect_camera=0,
        )
        server.controller.connect(0)
        server.controller.start_live_view("pc")
        assert server.controller.node_info()["connected"] is True
        assert server.controller.node_info()["live_view_active"] is True

        # Simulate camera power-off StateEvent.Shutdown -> must tear down stale session cleanly
        server.controller._on_camera_event(CameraEvent(kind="state", code=0x301, name="Shutdown"))
        for _ in range(30):
            if not server.controller.node_info()["connected"]:
                break
            time.sleep(0.05)
        assert server.controller.node_info()["connected"] is False

        # Watcher should automatically reconnect camera 0 and resume Live View within ~3.5s
        for _ in range(80):
            info = server.controller.node_info()
            if info["connected"] and info["live_view_active"]:
                break
            time.sleep(0.1)
        info = server.controller.node_info()
        assert info["connected"] is True
        assert info["live_view_active"] is True

        server.controller.shutdown()
        server.server_close()

    assert fake.leaked_handles() == {}
