"""Zero-dependency browser UI and HTTP/MJPEG/SSE server for edsdk-bridge."""

from __future__ import annotations

from edsdk_bridge.web.server import BridgeHttpServer, BridgeWebController, create_web_server

__all__ = [
    "BridgeHttpServer",
    "BridgeWebController",
    "create_web_server",
]
