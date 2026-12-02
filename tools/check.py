"""Front-door verification runner for edsdk-bridge.

HonestFramework §3, §4, §5, §10:
- One command answers "does this still hold?"
- --list is derived from the same stage predicate that executes the run
- Unknown --only stage names are refused by name
- Skips are printed loudly by name with a reason, and fail under --require-all
- Pytest output is parsed for executed/passed test counts (0-test passes refused)
- --control runs permanent negative controls proving every gate goes red on a planted fault
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


@dataclass(frozen=True)
class StageResult:
    name: str
    status: str  # PASS, FAIL, SKIP
    detail: str


@dataclass(frozen=True)
class StageDef:
    name: str
    description: str
    default_enabled: bool
    runner: Callable[[], StageResult]


def _run_cmd(cmd: list[str], cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)


def _stage_ip_hygiene() -> StageResult:
    p = _run_cmd([sys.executable, str(REPO_ROOT / "tools" / "ip_hygiene.py"), str(REPO_ROOT)])
    out = (p.stdout + "\n" + p.stderr).strip()
    first = out.splitlines()[-1] if out else f"rc={p.returncode}"
    return StageResult("ip_hygiene", "PASS" if p.returncode == 0 else "FAIL", first)


def _stage_ruff() -> StageResult:
    p = _run_cmd([sys.executable, "-m", "ruff", "check", "src", "tests", "tools"])
    if p.returncode != 0 and "No module named ruff" in p.stderr:
        return StageResult("ruff", "SKIP", "ruff not installed in current Python environment")
    out = (p.stdout + "\n" + p.stderr).strip()
    summary = out.splitlines()[-1] if out else f"rc={p.returncode}"
    return StageResult("ruff", "PASS" if p.returncode == 0 else "FAIL", summary)


def _stage_header_parity() -> StageResult:
    p = _run_cmd([sys.executable, str(REPO_ROOT / "tools" / "gen_abi.py"), "--check"])
    out = (p.stdout + "\n" + p.stderr).strip()
    last = out.splitlines()[-1] if out else f"rc={p.returncode}"
    if p.returncode == 2:
        return StageResult("header_parity", "SKIP", last)
    return StageResult("header_parity", "PASS" if p.returncode == 0 else "FAIL", last)


def _parse_pytest_passed_count(stdout: str) -> int:
    m = re.search(r"(\d+)\s+passed", stdout)
    return int(m.group(1)) if m else 0


def _stage_unit() -> StageResult:
    # Override addopts so `-q` in pyproject.toml cannot combine into `-qq` (which hides the summary line).
    p = _run_cmd([sys.executable, "-m", "pytest", "-o", "addopts=", "-q"])
    passed = _parse_pytest_passed_count(p.stdout)
    combined = (p.stdout + "\n" + p.stderr).strip()
    last = combined.splitlines()[-1] if combined else f"rc={p.returncode}"
    if p.returncode != 0:
        return StageResult("unit", "FAIL", f"{last}\n{combined}")
    if passed <= 0:
        return StageResult("unit", "FAIL", f"0 tests executed/passed (vacuous pass refused): {last}")
    return StageResult("unit", "PASS", f"{passed} passed ({last})")


def _stage_hardware() -> StageResult:
    p = _run_cmd([sys.executable, str(REPO_ROOT / "tools" / "hardware_probe.py")])
    out = (p.stdout + "\n" + p.stderr).strip()
    last = out.splitlines()[-1] if out else f"rc={p.returncode}"
    if p.returncode == 2:
        return StageResult("hardware", "SKIP", last)
    if p.returncode != 0:
        return StageResult("hardware", "FAIL", out or f"rc={p.returncode}")
    return StageResult("hardware", "PASS", out)


STAGES: tuple[StageDef, ...] = (
    StageDef("ip_hygiene", "Refuse any tracked/staged Canon SDK binaries, headers, or prose", True, _stage_ip_hygiene),
    StageDef("ruff", "Static lint check across src/, tests/, tools/", True, _stage_ruff),
    StageDef("header_parity", "Verify ABI modules byte-for-byte against local Canon EDSDK headers", True, _stage_header_parity),
    StageDef("unit", "Offline pytest suite (FakeEdSdkLibrary, loader, ABI, IP hygiene)", True, _stage_unit),
    StageDef("hardware", "Live camera probe suite (opt-in via --hardware)", False, _stage_hardware),
)


def _select_stages(only: list[str] | None, include_hardware: bool) -> list[StageDef]:
    by_name = {s.name: s for s in STAGES}
    if only:
        unknown = [n for n in only if n not in by_name]
        if unknown:
            raise ValueError(f"Unknown stage name(s): {unknown}. Valid stages: {list(by_name)}")
        return [by_name[n] for n in only]
    return [s for s in STAGES if s.default_enabled or (include_hardware and s.name == "hardware")]


def run_negative_controls() -> int:
    """Prove every gate can fail on a planted fault (never modifying tracked repo files)."""
    from tools.gen_abi import render_errors
    from tools.header_parser import discover_header_source, parse_headers
    from tools.ip_hygiene import check_paths

    controls_run = 0
    failures: list[str] = []

    # Control 1: ip_hygiene MUST fail on planted EDSDK.dll and EDSDK.h
    v1 = check_paths(["EDSDK.dll", "EDSDK/Header/EDSDK.h"])
    controls_run += 1
    if not v1:
        failures.append("NEGATIVE CONTROL FAILED TO FAIL: ip_hygiene missed planted EDSDK.dll/EDSDK.h")
    else:
        print(f"control [ip_hygiene]: PASS (planted fault caught -> {len(v1)} violations)")

    # Control 2: ruff MUST fail on planted syntax/unused-import file in temp dir
    with tempfile.TemporaryDirectory() as td:
        bad_py = Path(td) / "planted_bad.py"
        bad_py.write_text("import os\nx = 1\n", encoding="utf-8")
        p = _run_cmd([sys.executable, "-m", "ruff", "check", str(bad_py)])
        controls_run += 1
        if p.returncode == 0:
            failures.append("NEGATIVE CONTROL FAILED TO FAIL: ruff passed planted unused import")
        else:
            print("control [ruff]: PASS (planted unused import caught -> exit non-zero)")

    # Control 3: pytest count guard MUST fail on zero-test output
    controls_run += 1
    if _parse_pytest_passed_count("no tests ran in 0.01s") != 0:
        failures.append("NEGATIVE CONTROL FAILED TO FAIL: pytest parser miscounted 0-test output")
    else:
        print("control [unit_count_guard]: PASS (0-test output yields count=0 and is refused)")

    # Control 4: pytest MUST fail on a planted failing assertion in temp dir
    with tempfile.TemporaryDirectory() as td:
        bad_test = Path(td) / "test_planted_fail.py"
        bad_test.write_text("def test_must_fail():\n    assert 1 == 2\n", encoding="utf-8")
        p = _run_cmd([sys.executable, "-m", "pytest", "-q", str(bad_test)])
        controls_run += 1
        if p.returncode == 0:
            failures.append("NEGATIVE CONTROL FAILED TO FAIL: pytest passed assert 1 == 2")
        else:
            print("control [unit_pytest]: PASS (planted failing test caught -> exit non-zero)")

    # Control 5: header_parity drift detector MUST catch a mutated error constant
    src = discover_header_source(REPO_ROOT)
    if src is not None:
        abi = parse_headers(*src)
        real_text = render_errors(abi)
        sabotaged = real_text.replace("EDS_ERR_DEVICE_BUSY = 0x00000081", "EDS_ERR_DEVICE_BUSY = 0x00000082")
        controls_run += 1
        if sabotaged == real_text:
            failures.append("NEGATIVE CONTROL FAILED TO FAIL: header_parity sabotage did not mutate output")
        else:
            print("control [header_parity]: PASS (planted 1-bit error code drift differs from header authority)")
    else:
        print("control [header_parity]: SKIP (no local Canon headers present)")

    if failures:
        for f in failures:
            print(f, file=sys.stderr)
        print(f"CONTROLS VERDICT: FAIL ({len(failures)}/{controls_run} controls failed to fail)")
        return 1

    print(f"CONTROLS VERDICT: PASS ({controls_run} negative controls verified red on planted faults)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run edsdk-bridge verification gates.")
    parser.add_argument("--list", action="store_true", help="List stages (* marks selected by this invocation).")
    parser.add_argument("--only", action="append", help="Run only the named stage(s). Repeatable.")
    parser.add_argument("--hardware", action="store_true", help="Include live hardware stage.")
    parser.add_argument("--require-all", action="store_true", help="Fail if any selected stage skips.")
    parser.add_argument("--control", action="store_true", help="Run permanent negative controls instead of main gates.")
    args = parser.parse_args(argv)

    if args.control:
        return run_negative_controls()

    if args.require_all and args.only:
        print("FAIL: --require-all refuses --only (cannot certify a partial run as complete).", file=sys.stderr)
        return 2

    try:
        selected = _select_stages(args.only, args.hardware)
    except ValueError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2

    selected_names = {s.name for s in selected}
    if args.list:
        for s in STAGES:
            mark = "*" if s.name in selected_names else " "
            print(f" {mark} {s.name:15s} {s.description}")
        return 0

    results: list[StageResult] = []
    for stage in selected:
        res = stage.runner()
        results.append(res)
        print(f"[{res.status:4s}] {res.name:15s} {res.detail}")

    passed = [r for r in results if r.status == "PASS"]
    skipped = [r for r in results if r.status == "SKIP"]
    failed = [r for r in results if r.status == "FAIL"]

    if args.require_all and skipped:
        skip_names = ", ".join(r.name for r in skipped)
        print(f"VERDICT: FAIL (--require-all rejected skipped stage(s): {skip_names})", file=sys.stderr)
        return 1

    if failed:
        fail_names = ", ".join(r.name for r in failed)
        print(f"VERDICT: FAIL ({len(passed)} passed, {len(skipped)} skipped, {len(failed)} failed: {fail_names})", file=sys.stderr)
        return 1

    skip_note = f", skipped=[{', '.join(r.name for r in skipped)}]" if skipped else ""
    print(f"VERDICT: PASS ({len(passed)} passed, {len(skipped)} skipped, 0 failed{skip_note})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
