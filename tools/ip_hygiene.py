"""IP and privacy hygiene gate for edsdk-bridge.

Refuses any tracked or staged Canon proprietary SDK binaries, headers, archives,
documentation PDFs, or verbatim Canon header blocks.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

FORBIDDEN_DIR_PREFIXES = (
    "edsdk/",
    "edsdk_64/",
)

FORBIDDEN_BASENAMES = frozenset(
    {
        "edsdk.h",
        "edsdktypes.h",
        "edsdkerrors.h",
        "edsdk.dll",
        "edsimage.dll",
        "libedsdk.so",
        "edsdk.lib",
        "focusstackinglib.dll",
    }
)

FORBIDDEN_EXTENSIONS = frozenset(
    {
        ".dll",
        ".so",
        ".dylib",
        ".lib",
        ".zip",
        ".pdf",
        ".framework",
    }
)

# Assembled without embedding literal verbatim header prose as a contiguous block.
FORBIDDEN_CONTENT_MARKERS = (
    "Written and developed by " + "Canon Inc.",
    "Copyright " + "Canon Inc. 2006",
)


@dataclass(frozen=True)
class HygieneViolation:
    path: str
    rule: str
    detail: str


def check_paths(
    paths: Iterable[str],
    read_text: Callable[[str], str | None] | None = None,
) -> list[HygieneViolation]:
    """Check a collection of repository-relative POSIX paths for IP/privacy violations."""
    violations: list[HygieneViolation] = []
    for raw_path in paths:
        norm = raw_path.replace("\\", "/").lstrip("./")
        low = norm.lower()
        name = low.rsplit("/", 1)[-1]

        for prefix in FORBIDDEN_DIR_PREFIXES:
            if low.startswith(prefix) or f"/{prefix}" in low:
                violations.append(
                    HygieneViolation(
                        path=norm,
                        rule="forbidden_directory",
                        detail=f"matches forbidden Canon SDK directory prefix '{prefix}'",
                    )
                )
                break

        if name in FORBIDDEN_BASENAMES:
            violations.append(
                HygieneViolation(
                    path=norm,
                    rule="forbidden_filename",
                    detail=f"matches forbidden Canon SDK filename '{name}'",
                )
            )

        for ext in FORBIDDEN_EXTENSIONS:
            if low.endswith(ext) or f"{ext}/" in low:
                violations.append(
                    HygieneViolation(
                        path=norm,
                        rule="forbidden_extension",
                        detail=f"matches forbidden binary/archive/doc extension '{ext}'",
                    )
                )
                break

        if read_text is not None:
            content = read_text(norm)
            if content is not None:
                for marker in FORBIDDEN_CONTENT_MARKERS:
                    if marker in content:
                        violations.append(
                            HygieneViolation(
                                path=norm,
                                rule="forbidden_header_prose",
                                detail=f"contains Canon SDK header marker '{marker}'",
                            )
                        )

    return violations


def _git_paths(repo_root: Path) -> list[str]:
    tracked = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    staged = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--cached", "--name-only"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    untracked_non_ignored = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    return sorted({p.strip() for p in (*tracked, *staged, *untracked_non_ignored) if p.strip()})


def run_repo_check(repo_root: Path) -> tuple[int, list[HygieneViolation]]:
    """Run IP hygiene against all tracked and staged files in repo_root."""
    paths = _git_paths(repo_root)

    def _read_text(rel: str) -> str | None:
        p = repo_root / rel
        if not p.is_file():
            return None
        try:
            raw = p.read_bytes()
        except OSError:
            return None
        if b"\x00" in raw[:4096]:
            return None
        return raw.decode("utf-8", errors="ignore")

    violations = check_paths(paths, read_text=_read_text)
    return len(paths), violations


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(argv[0]).resolve() if argv else Path(__file__).resolve().parent.parent
    checked, violations = run_repo_check(repo_root)
    if checked == 0:
        print("FAIL [ip_hygiene] 0 files checked (vacuous pass refused)", file=sys.stderr)
        return 1
    if violations:
        for v in violations:
            print(f"FAIL [ip_hygiene] {v.path}: {v.rule} ({v.detail})", file=sys.stderr)
        print(f"ip_hygiene: FAILED ({len(violations)} violation(s) across {checked} candidate files)")
        return 1
    print(f"ip_hygiene: PASS ({checked} candidate files checked, 0 violations)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
