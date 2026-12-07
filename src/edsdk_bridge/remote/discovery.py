"""Pure-stdlib UDP LAN discovery beacon for edsdk-bridge Pi Zero / remote camera nodes.

Allows `edsdk-bridge hub` to discover `edsdk-bridge node` instances on the same LAN
without requiring `zeroconf` or third-party dependencies. For routed / Tailscale
networks, nodes can always be added explicitly by `http://<host>:<port>`.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Callable
from typing import Any

DEFAULT_BEACON_PORT = 48765
BEACON_SERVICE_ID = "edsdk-bridge-node-v1"


class NodeBeaconBroadcaster:
    """Periodically broadcasts node metadata over UDP on the local LAN."""

    def __init__(
        self,
        info_provider: Callable[[], dict[str, Any]],
        *,
        http_port: int,
        beacon_port: int = DEFAULT_BEACON_PORT,
        interval_s: float = 2.5,
        broadcast_addr: str = "255.255.255.255",
    ) -> None:
        self._info_provider = info_provider
        self._http_port = int(http_port)
        self._beacon_port = int(beacon_port)
        self._interval_s = max(0.5, float(interval_s))
        self._broadcast_addr = str(broadcast_addr)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="edsdk-node-beacon",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _build_packet(self) -> bytes:
        info = self._info_provider()
        payload = {
            "service": BEACON_SERVICE_ID,
            "node_name": info.get("node_name"),
            "hostname": info.get("hostname"),
            "port": self._http_port,
            "platform": info.get("platform"),
            "arch": info.get("arch"),
            "camera_model": info.get("camera_model"),
            "connected": bool(info.get("connected", False)),
            "auth_required": bool(info.get("auth_required", False)),
            "version": info.get("version"),
        }
        return json.dumps(payload).encode("utf-8")

    def _loop(self) -> None:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except OSError:
            return
        try:
            while not self._stop.is_set():
                try:
                    pkt = self._build_packet()
                    sock.sendto(pkt, (self._broadcast_addr, self._beacon_port))
                except OSError:
                    pass
                self._stop.wait(self._interval_s)
        finally:
            try:
                sock.close()
            except OSError:
                pass


def discover_lan_nodes(
    *,
    timeout_s: float = 2.0,
    beacon_port: int = DEFAULT_BEACON_PORT,
    bind_host: str = "",
) -> list[dict[str, Any]]:
    """Listen for `edsdk-bridge node` UDP LAN beacons for `timeout_s` seconds."""
    found: dict[tuple[str, int], dict[str, Any]] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sock.bind((bind_host, int(beacon_port)))
        sock.settimeout(0.25)
        deadline = time.monotonic() + max(0.2, float(timeout_s))
        while time.monotonic() < deadline:
            try:
                raw, addr = sock.recvfrom(4096)
            except TimeoutError:
                continue
            except OSError:
                break
            try:
                msg = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(msg, dict) or msg.get("service") != BEACON_SERVICE_ID:
                continue
            port = int(msg.get("port", 8765))
            ip = str(addr[0])
            key = (ip, port)
            found[key] = {
                "url": f"http://{ip}:{port}",
                "ip": ip,
                "port": port,
                "node_name": msg.get("node_name") or msg.get("hostname") or ip,
                "hostname": msg.get("hostname") or ip,
                "platform": msg.get("platform"),
                "arch": msg.get("arch"),
                "camera_model": msg.get("camera_model"),
                "connected": bool(msg.get("connected", False)),
                "auth_required": bool(msg.get("auth_required", False)),
                "version": msg.get("version"),
            }
    except OSError:
        return []
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return list(found.values())
