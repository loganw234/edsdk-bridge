"""Declarative, zero-dependency AI-agent tool-dispatch seam for edsdk-bridge.

Provides JSON-Schema tool definitions and a safe-by-default `dispatch()` entry point
that can be wrapped by an MCP server, LLM function-calling adapter, or HTTP service
in a few dozen lines without adding any runtime dependencies to edsdk-bridge core.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from edsdk_bridge.backend import CameraBackendProtocol
from edsdk_bridge.errors import BridgeError, RefusalError
from edsdk_bridge.workflows import (
    BracketPlan,
    BracketStep,
    run_bracket_sequence,
    validate_bracket_plan,
)


@dataclass(frozen=True)
class ToolSpec:
    """Declarative metadata and JSON Schema for one camera tool."""

    name: str
    description: str
    mutates_hardware: bool
    input_schema: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "mutates_hardware": self.mutates_hardware,
            "input_schema": self.input_schema,
        }


def _camera_index_prop() -> dict[str, Any]:
    return {"type": "integer", "minimum": 0, "default": 0, "description": "Zero-based camera index."}


class ToolRegistry:
    """Safe-by-default JSON tool dispatcher over a CameraBackendProtocol."""

    def __init__(self, manager: CameraBackendProtocol) -> None:
        self._manager = manager
        self._specs: dict[str, ToolSpec] = {}
        self._handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}
        self._register_builtin_tools()

    def _register(
        self,
        spec: ToolSpec,
        handler: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> None:
        self._specs[spec.name] = spec
        self._handlers[spec.name] = handler

    def list_tools(self, *, include_mutating: bool = True) -> list[dict[str, Any]]:
        """Return JSON-serializable tool schemas (optionally restricted to read-only tools)."""
        return [
            spec.to_dict()
            for spec in self._specs.values()
            if include_mutating or not spec.mutates_hardware
        ]

    def dispatch(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        allow_mutating: bool = False,
    ) -> dict[str, Any]:
        """Execute a named tool and return a uniform structured JSON envelope."""
        args = dict(arguments) if arguments else {}
        spec = self._specs.get(tool_name)
        if spec is None:
            err = RefusalError(
                f"Unknown tool '{tool_name}'.",
                capability="tool_dispatch",
                requested=tool_name,
                allowed=sorted(self._specs.keys()),
            )
            return {"ok": False, "tool": tool_name, "error": err.to_dict()}

        if spec.mutates_hardware and not allow_mutating:
            err = RefusalError(
                f"Tool '{tool_name}' mutates camera hardware and requires allow_mutating=True.",
                capability="hardware_mutation_guard",
                requested=tool_name,
            )
            return {"ok": False, "tool": tool_name, "error": err.to_dict()}

        try:
            data = self._handlers[tool_name](args)
            return {"ok": True, "tool": tool_name, "data": data}
        except BridgeError as exc:
            return {"ok": False, "tool": tool_name, "error": exc.to_dict()}

    def _register_builtin_tools(self) -> None:
        self._register(
            ToolSpec(
                name="list_cameras",
                description="Enumerate connected Canon cameras without opening a session.",
                mutates_hardware=False,
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            ),
            lambda _a: {"cameras": [c.to_dict() for c in self._manager.list_cameras()]},
        )

        self._register(
            ToolSpec(
                name="inspect_camera",
                description="Return complete camera info, exposure, live PropertyDesc capabilities, and Focus Shift support.",
                mutates_hardware=False,
                input_schema={
                    "type": "object",
                    "properties": {"camera_index": _camera_index_prop()},
                    "additionalProperties": False,
                },
            ),
            self._tool_inspect_camera,
        )

        self._register(
            ToolSpec(
                name="get_exposure",
                description="Read current ISO, aperture, shutter speed, and AE mode from the camera.",
                mutates_hardware=False,
                input_schema={
                    "type": "object",
                    "properties": {"camera_index": _camera_index_prop()},
                    "additionalProperties": False,
                },
            ),
            self._tool_get_exposure,
        )

        self._register(
            ToolSpec(
                name="list_card_files",
                description="List files stored across all memory card volumes in the camera.",
                mutates_hardware=False,
                input_schema={
                    "type": "object",
                    "properties": {"camera_index": _camera_index_prop()},
                    "additionalProperties": False,
                },
            ),
            self._tool_list_card_files,
        )

        self._register(
            ToolSpec(
                name="validate_brackets",
                description="Dry-run validate a bracket plan against the camera's live PropertyDesc without firing the shutter.",
                mutates_hardware=False,
                input_schema={
                    "type": "object",
                    "required": ["steps"],
                    "properties": {
                        "camera_index": _camera_index_prop(),
                        "save_to": {"type": "string", "enum": ["host", "camera", "both"], "default": "camera"},
                        "download_dir": {"type": "string"},
                        "steps": {
                            "type": "array",
                            "minItems": 1,
                            "items": {
                                "type": "object",
                                "required": ["name"],
                                "properties": {
                                    "name": {"type": "string"},
                                    "iso": {"type": ["integer", "string"]},
                                    "aperture": {"type": ["number", "string"]},
                                    "shutter_speed": {"type": ["string", "number"]},
                                    "frames": {"type": "integer", "minimum": 1, "default": 1},
                                    "delay_s": {"type": "number", "minimum": 0, "default": 0.0},
                                },
                            },
                        },
                    },
                },
            ),
            self._tool_validate_brackets,
        )

        self._register(
            ToolSpec(
                name="set_exposure",
                description="Set ISO, aperture, and/or shutter speed validated against live PropertyDesc with readback verification.",
                mutates_hardware=True,
                input_schema={
                    "type": "object",
                    "properties": {
                        "camera_index": _camera_index_prop(),
                        "iso": {"type": ["integer", "string"]},
                        "aperture": {"type": ["number", "string"]},
                        "shutter_speed": {"type": ["string", "number"]},
                        "verify": {"type": "boolean", "default": True},
                    },
                    "additionalProperties": False,
                },
            ),
            self._tool_set_exposure,
        )

        self._register(
            ToolSpec(
                name="shoot",
                description="Trigger one still capture and optionally download the resulting file(s) with SHA-256 provenance.",
                mutates_hardware=True,
                input_schema={
                    "type": "object",
                    "properties": {
                        "camera_index": _camera_index_prop(),
                        "save_to": {"type": "string", "enum": ["host", "camera", "both"], "default": "host"},
                        "download_dir": {"type": "string"},
                        "mode": {
                            "type": "string",
                            "enum": ["press_shutter", "press_shutter_no_af", "take_picture"],
                            "default": "press_shutter",
                        },
                        "timeout": {"type": "number", "default": 15.0},
                    },
                    "additionalProperties": False,
                },
            ),
            self._tool_shoot,
        )

        self._register(
            ToolSpec(
                name="capture_evf_frame",
                description="Enable Live View briefly, grab one EVF JPEG frame, save to output_path, and return provenance metadata.",
                mutates_hardware=True,
                input_schema={
                    "type": "object",
                    "required": ["output_path"],
                    "properties": {
                        "camera_index": _camera_index_prop(),
                        "output_path": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
            ),
            self._tool_capture_evf_frame,
        )

        self._register(
            ToolSpec(
                name="get_white_balance",
                description="Read current White Balance mode, Kelvin color temperature, and live allowed choices.",
                mutates_hardware=False,
                input_schema={
                    "type": "object",
                    "properties": {"camera_index": _camera_index_prop()},
                    "additionalProperties": False,
                },
            ),
            self._tool_get_white_balance,
        )

        self._register(
            ToolSpec(
                name="set_white_balance",
                description="Set White Balance mode (e.g. Auto, Daylight, ColorTemp) and/or Kelvin color temperature.",
                mutates_hardware=True,
                input_schema={
                    "type": "object",
                    "properties": {
                        "camera_index": _camera_index_prop(),
                        "mode": {"type": "string"},
                        "color_temperature_k": {"type": "integer", "minimum": 1500, "maximum": 15000},
                    },
                    "additionalProperties": False,
                },
            ),
            self._tool_set_white_balance,
        )

        self._register(
            ToolSpec(
                name="run_brackets",
                description="Validate and execute an exposure bracketing sequence.",
                mutates_hardware=True,
                input_schema={
                    "type": "object",
                    "required": ["steps"],
                    "properties": {
                        "camera_index": _camera_index_prop(),
                        "save_to": {"type": "string", "enum": ["host", "camera", "both"], "default": "host"},
                        "download_dir": {"type": "string"},
                        "mode": {
                            "type": "string",
                            "enum": ["press_shutter", "press_shutter_no_af", "take_picture"],
                            "default": "press_shutter_no_af",
                        },
                        "restore_exposure": {"type": "boolean", "default": True},
                        "steps": {"type": "array", "minItems": 1},
                    },
                },
            ),
            self._tool_run_brackets,
        )

    def _tool_inspect_camera(self, args: dict[str, Any]) -> dict[str, Any]:
        idx = int(args.get("camera_index", 0))
        with self._manager.open(idx) as cam:
            return cam.snapshot()

    def _tool_get_exposure(self, args: dict[str, Any]) -> dict[str, Any]:
        idx = int(args.get("camera_index", 0))
        with self._manager.open(idx) as cam:
            return cam.get_exposure().to_dict()

    def _tool_list_card_files(self, args: dict[str, Any]) -> dict[str, Any]:
        idx = int(args.get("camera_index", 0))
        with self._manager.open(idx) as cam:
            files = cam.list_card_files()
            return {"count": len(files), "files": [f.to_dict() for f in files]}

    def _parse_bracket_plan(self, args: dict[str, Any], default_save_to: str) -> BracketPlan:
        raw_steps = args.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            raise RefusalError("'steps' must be a non-empty list of bracket objects.", capability="brackets")
        steps = tuple(
            BracketStep(
                name=str(s.get("name", f"Step {i + 1}")),
                iso=s.get("iso"),
                aperture=s.get("aperture"),
                shutter_speed=s.get("shutter_speed"),
                frames=int(s.get("frames", 1)),
                delay_s=float(s.get("delay_s", 0.0)),
            )
            for i, s in enumerate(raw_steps)
        )
        return BracketPlan(
            steps=steps,
            save_to=str(args.get("save_to", default_save_to)),
            download_dir=args.get("download_dir"),
            mode=str(args.get("mode", "press_shutter_no_af")),
            restore_exposure=bool(args.get("restore_exposure", True)),
        )

    def _tool_validate_brackets(self, args: dict[str, Any]) -> dict[str, Any]:
        idx = int(args.get("camera_index", 0))
        plan = self._parse_bracket_plan(args, default_save_to="camera")
        with self._manager.open(idx) as cam:
            items = validate_bracket_plan(cam, plan)
            return {
                "all_valid": all(i.valid for i in items),
                "results": [i.to_dict() for i in items],
            }

    def _tool_set_exposure(self, args: dict[str, Any]) -> dict[str, Any]:
        idx = int(args.get("camera_index", 0))
        with self._manager.open(idx) as cam:
            updated = cam.set_exposure(
                iso=args.get("iso"),
                aperture=args.get("aperture"),
                shutter_speed=args.get("shutter_speed"),
                verify=bool(args.get("verify", True)),
            )
            return updated.to_dict()

    def _tool_shoot(self, args: dict[str, Any]) -> dict[str, Any]:
        idx = int(args.get("camera_index", 0))
        with self._manager.open(idx) as cam:
            res = cam.shoot(
                save_to=str(args.get("save_to", "host")),
                download_dir=args.get("download_dir"),
                mode=str(args.get("mode", "press_shutter")),
                timeout=float(args.get("timeout", 15.0)),
            )
            return res.to_dict()

    def _tool_capture_evf_frame(self, args: dict[str, Any]) -> dict[str, Any]:
        out_raw = args.get("output_path")
        if not out_raw:
            raise RefusalError("capture_evf_frame requires 'output_path'.", capability="evf_frame")
        idx = int(args.get("camera_index", 0))
        out_path = Path(str(out_raw)).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with self._manager.open(idx) as cam:
            cam.start_live_view("pc")
            try:
                frame = cam.capture_evf_frame()
            finally:
                cam.stop_live_view()
        out_path.write_bytes(frame.jpeg_bytes)
        payload = frame.to_dict()
        payload["output_path"] = str(out_path)
        return payload

    def _tool_get_white_balance(self, args: dict[str, Any]) -> dict[str, Any]:
        idx = int(args.get("camera_index", 0))
        with self._manager.open(idx) as cam:
            wb_fn = getattr(cam, "get_white_balance", None)
            if not callable(wb_fn):
                raise RefusalError("Backend does not expose get_white_balance().", capability="white_balance")
            return wb_fn().to_dict()

    def _tool_set_white_balance(self, args: dict[str, Any]) -> dict[str, Any]:
        idx = int(args.get("camera_index", 0))
        with self._manager.open(idx) as cam:
            wb_fn = getattr(cam, "set_white_balance", None)
            if not callable(wb_fn):
                raise RefusalError("Backend does not expose set_white_balance().", capability="white_balance")
            temp = args.get("color_temperature_k")
            return wb_fn(
                mode=args.get("mode"),
                color_temperature_k=int(temp) if temp is not None else None,
            ).to_dict()

    def _tool_run_brackets(self, args: dict[str, Any]) -> dict[str, Any]:
        idx = int(args.get("camera_index", 0))
        plan = self._parse_bracket_plan(args, default_save_to="host")
        with self._manager.open(idx) as cam:
            res = run_bracket_sequence(cam, plan)
            return res.to_dict()
