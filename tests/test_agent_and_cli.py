"""Tests for declarative AI-agent ToolRegistry seam and edsdk-bridge --json CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from edsdk_bridge import CameraManager, ToolRegistry
from edsdk_bridge.cli import main as cli_main
from edsdk_bridge.testing import FakeEdSdkLibrary, make_r8_profile, make_r10_profile


def test_tool_registry_read_only_default_and_mutating_opt_in(tmp_path: Path) -> None:
    sdk = FakeEdSdkLibrary([make_r8_profile(), make_r10_profile()])
    with CameraManager.from_fake(sdk) as mgr:
        reg = ToolRegistry(mgr)

        all_tools = reg.list_tools(include_mutating=True)
        ro_tools = reg.list_tools(include_mutating=False)
        assert len(all_tools) > len(ro_tools) > 0
        assert all(not t["mutates_hardware"] for t in ro_tools)
        # All schemas are JSON-serializable
        assert json.loads(json.dumps(all_tools)) == all_tools

        # Read-only tools succeed with default allow_mutating=False
        listed = reg.dispatch("list_cameras")
        assert listed["ok"] is True
        assert len(listed["data"]["cameras"]) == 2

        inspected = reg.dispatch("inspect_camera", {"camera_index": 1})
        assert inspected["ok"] is True
        assert inspected["data"]["info"]["model"] == "Canon EOS R10"

        # Mutating tools are REFUSED by default
        blocked = reg.dispatch("shoot", {"save_to": "camera"})
        assert blocked["ok"] is False
        assert blocked["error"]["details"]["capability"] == "hardware_mutation_guard"

        # Unknown tools are REFUSED by name
        unknown = reg.dispatch("self_destruct")
        assert unknown["ok"] is False
        assert unknown["error"]["details"]["capability"] == "tool_dispatch"

        # Mutating tools succeed when allow_mutating=True is explicitly granted
        updated = reg.dispatch(
            "set_exposure",
            {"camera_index": 0, "iso": 400, "shutter_speed": "1/250"},
            allow_mutating=True,
        )
        assert updated["ok"] is True
        assert updated["data"]["iso"] == "400"

        shot = reg.dispatch(
            "shoot",
            {"camera_index": 0, "save_to": "host", "download_dir": str(tmp_path)},
            allow_mutating=True,
        )
        assert shot["ok"] is True
        assert len(shot["data"]["files"]) == 1

        evf_out = tmp_path / "evf.jpg"
        evf = reg.dispatch(
            "capture_evf_frame",
            {"camera_index": 0, "output_path": str(evf_out)},
            allow_mutating=True,
        )
        assert evf["ok"] is True
        assert evf_out.is_file()

    assert sdk.leaked_handles() == {}


def test_cli_json_subcommands_offline_fake_profile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_main(["--json", "tools", "--read-only"]) == 0
    tools_out = json.loads(capsys.readouterr().out)
    assert tools_out["ok"] is True
    assert all(not t["mutates_hardware"] for t in tools_out["tools"])

    assert cli_main(["--fake-profile", "r10", "--json", "list"]) == 0
    list_out = json.loads(capsys.readouterr().out)
    assert list_out["ok"] is True
    assert list_out["cameras"][0]["model"] == "Canon EOS R10"

    assert cli_main(["--fake-profile", "r10", "--json", "inspect"]) == 0
    insp_out = json.loads(capsys.readouterr().out)
    assert insp_out["ok"] is True
    assert insp_out["snapshot"]["info"]["model"] == "Canon EOS R10"

    assert cli_main(["--fake-profile", "r10", "--json", "shoot", "--save-to", "host", "--out", str(tmp_path)]) == 0
    shoot_out = json.loads(capsys.readouterr().out)
    assert shoot_out["ok"] is True
    assert len(shoot_out["capture"]["files"]) == 1

    # Invalid ISO returns non-zero with structured refusal JSON
    assert cli_main(["--fake-profile", "r10", "--json", "set", "--iso", "137"]) == 1
    err_out = json.loads(capsys.readouterr().out)
    assert err_out["ok"] is False
    assert err_out["error"]["error_type"] == "refusal"
