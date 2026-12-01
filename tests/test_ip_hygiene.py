"""Tests for IP and privacy hygiene gate (including planted-fault negative controls)."""

from __future__ import annotations

from pathlib import Path

from tools.ip_hygiene import check_paths, run_repo_check

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_repo_has_zero_ip_hygiene_violations() -> None:
    checked, violations = run_repo_check(REPO_ROOT)
    assert violations == [], f"Unexpected IP/privacy violations: {violations}"
    assert checked > 0, "ip_hygiene checked 0 files (vacuous pass refused)"


def test_ip_hygiene_catches_planted_canon_dll() -> None:
    violations = check_paths(["EDSDK.dll"])
    rules = {v.rule for v in violations}
    assert "forbidden_filename" in rules
    assert "forbidden_extension" in rules


def test_ip_hygiene_catches_planted_canon_header_in_subdir() -> None:
    violations = check_paths(["EDSDK/Header/EDSDK.h"])
    rules = {v.rule for v in violations}
    assert "forbidden_directory" in rules
    assert "forbidden_filename" in rules


def test_ip_hygiene_catches_planted_canon_copyright_prose() -> None:
    fake_prose = "/* Written and developed by " + "Canon Inc. */\n"
    violations = check_paths(
        ["src/edsdk_bridge/suspicious.py"],
        read_text=lambda _: fake_prose,
    )
    assert any(v.rule == "forbidden_header_prose" for v in violations)


def test_ip_hygiene_allows_clean_python_sources() -> None:
    violations = check_paths(
        ["src/edsdk_bridge/abi/errors.py", "tests/test_ip_hygiene.py", "README.md"],
        read_text=lambda _: "# clean bridge source\n",
    )
    assert violations == []
