"""Parser for Canon EDSDK C headers (EDSDK.h, EDSDKTypes.h, EDSDKErrors.h).

Used locally by `tools/gen_abi.py` and `tools/check.py` (stage `header_parity`)
to treat Canon's official headers as the verification authority without
committing any Canon header files or copyrighted prose into this repository.
"""

from __future__ import annotations

import ast
import os
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

HEADER_NAMES = ("EDSDK.h", "EDSDKTypes.h", "EDSDKErrors.h")


@dataclass(frozen=True)
class EnumDef:
    name: str
    members: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class StructField:
    name: str
    c_type: str
    array_len: int | None = None


@dataclass(frozen=True)
class StructDef:
    name: str
    fields: tuple[StructField, ...]


@dataclass(frozen=True)
class FuncParam:
    name: str
    c_type: str


@dataclass(frozen=True)
class FuncDef:
    name: str
    restype: str
    params: tuple[FuncParam, ...]
    platform_variant_param: dict[str, tuple[int, str]] | None = None


@dataclass(frozen=True)
class ParsedAbi:
    source_description: str
    error_constants: dict[str, int]
    constants: dict[str, int]
    enums: tuple[EnumDef, ...]
    structs: tuple[StructDef, ...]
    functions: tuple[FuncDef, ...]


def discover_header_source(repo_root: Path) -> tuple[str, dict[str, str]] | None:
    """Locate official Canon EDSDK headers from env var or local ignored EDSDK/ folder.

    Returns (source_description, {filename: text}) or None if no local headers exist.
    """
    env_dir = os.environ.get("EDSDK_HEADER_DIR")
    if env_dir:
        base = Path(env_dir)
        if all((base / h).is_file() for h in HEADER_NAMES):
            texts = {h: (base / h).read_text(encoding="utf-8-sig", errors="replace") for h in HEADER_NAMES}
            return (f"dir:{base}", texts)

    env_zip = os.environ.get("EDSDK_SDK_ZIP")
    candidates: list[Path] = []
    if env_zip:
        candidates.append(Path(env_zip))

    edsdk_dir = repo_root / "EDSDK"
    if edsdk_dir.is_dir():
        # Prefer standard Windows or Linux SDK zip over Raw_Win (which adds optional RAW Develop APIs)
        zips = sorted(edsdk_dir.glob("EDSDK_v*_Windows.zip"), reverse=True)
        zips += sorted(edsdk_dir.glob("EDSDK_v*_Linux.zip"), reverse=True)
        candidates.extend(zips)

    for zp in candidates:
        if not zp.is_file():
            continue
        with zipfile.ZipFile(zp) as z:
            names = z.namelist()
            found: dict[str, str] = {}
            for h in HEADER_NAMES:
                matches = [n for n in names if n.endswith(f"/Header/{h}") or n == f"Header/{h}"]
                if matches:
                    found[h] = z.read(matches[0]).decode("utf-8-sig", errors="replace")
            if len(found) == len(HEADER_NAMES):
                return (f"zip:{zp.name}", found)

    return None


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return text


def _clean_c_int_expr(expr: str) -> str:
    # Remove C integer literal suffixes like 0x00000001L, 128UL, 0xFFu
    expr = re.sub(r"\b(0[xX][0-9a-fA-F]+|\d+)[uUlL]+\b", r"\1", expr)
    return expr.strip()


def _eval_int_expr(expr: str, env: dict[str, int]) -> int:
    cleaned = _clean_c_int_expr(expr)
    node = ast.parse(cleaned, mode="eval")

    def _eval(n: ast.AST) -> int:
        if isinstance(n, ast.Expression):
            return _eval(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, int):
            return int(n.value)
        if isinstance(n, ast.Name):
            if n.id not in env:
                raise KeyError(f"Unknown symbol '{n.id}' in expression '{expr}'")
            return env[n.id]
        if isinstance(n, ast.UnaryOp):
            val = _eval(n.operand)
            if isinstance(n.op, ast.USub):
                return -val
            if isinstance(n.op, ast.UAdd):
                return +val
            if isinstance(n.op, ast.Invert):
                return ~val
        if isinstance(n, ast.BinOp):
            lval = _eval(n.left)
            rval = _eval(n.right)
            if isinstance(n.op, ast.BitOr):
                return lval | rval
            if isinstance(n.op, ast.BitAnd):
                return lval & rval
            if isinstance(n.op, ast.BitXor):
                return lval ^ rval
            if isinstance(n.op, ast.LShift):
                return lval << rval
            if isinstance(n.op, ast.RShift):
                return lval >> rval
            if isinstance(n.op, ast.Add):
                return lval + rval
            if isinstance(n.op, ast.Sub):
                return lval - rval
            if isinstance(n.op, ast.Mult):
                return lval * rval
        raise ValueError(f"Unsupported AST node {type(n).__name__} in '{expr}'")

    return _eval(node)


def _parse_defines(text: str, prefixes: tuple[str, ...], env: dict[str, int]) -> dict[str, int]:
    result: dict[str, int] = {}
    clean = _strip_comments(text)
    for m in re.finditer(r"^\s*#define\s+(\w+)\s+(.+?)\s*$", clean, flags=re.M):
        name, raw_val = m.group(1), m.group(2).strip()
        if not any(name.startswith(p) for p in prefixes):
            continue
        val = _eval_int_expr(raw_val, {**env, **result})
        result[name] = val
    return result


def _parse_enums(text: str, env: dict[str, int]) -> tuple[EnumDef, ...]:
    clean = _strip_comments(text)
    enums: list[EnumDef] = []
    local_env = dict(env)

    for m in re.finditer(r"typedef\s+enum\s*\w*\s*\{([^}]*)\}\s*(\w+)\s*;", clean, flags=re.S):
        body, enum_name = m.group(1), m.group(2)
        members: list[tuple[str, int]] = []
        next_val = 0
        for raw_item in body.split(","):
            item = raw_item.strip()
            if not item:
                continue
            # Strip any preprocessor lines inside enum blocks if present
            lines = [ln.strip() for ln in item.splitlines() if ln.strip() and not ln.strip().startswith("#")]
            item = " ".join(lines).strip()
            if not item:
                continue
            if "=" in item:
                k, v_expr = item.split("=", 1)
                k = k.strip()
                val = _eval_int_expr(v_expr.strip(), local_env)
            else:
                k = item
                val = next_val
            members.append((k, val))
            local_env[k] = val
            next_val = val + 1
        enums.append(EnumDef(name=enum_name, members=tuple(members)))
    return tuple(enums)


def _normalize_c_type(raw: str) -> str:
    s = " ".join(raw.split())
    s = re.sub(r"\s*\*\s*", "*", s)
    return s.strip()


def _parse_structs(text: str, env: dict[str, int]) -> tuple[StructDef, ...]:
    clean = _strip_comments(text)
    structs: list[StructDef] = []
    for m in re.finditer(r"typedef\s+struct\s*\w*\s*\{([^}]*)\}\s*(\w+)\s*;", clean, flags=re.S):
        body, struct_name = m.group(1), m.group(2)
        fields: list[StructField] = []
        for stmt in body.split(";"):
            stmt = " ".join(
                ln.strip()
                for ln in stmt.splitlines()
                if ln.strip() and not ln.strip().startswith("#")
            ).strip()
            if not stmt:
                continue
            arr_match = re.match(r"^(.+?)\s+(\*?\w+)\s*\[\s*([^\]]+)\s*\]$", stmt)
            if arr_match:
                c_type = _normalize_c_type(arr_match.group(1))
                fname = arr_match.group(2)
                if fname.startswith("*"):
                    c_type += "*"
                    fname = fname[1:]
                arr_len = _eval_int_expr(arr_match.group(3), env)
                fields.append(StructField(name=fname, c_type=c_type, array_len=arr_len))
            else:
                scalar_match = re.match(r"^(.+?)\s+(\**)(\w+)$", stmt)
                if not scalar_match:
                    raise ValueError(f"Could not parse struct field '{stmt}' in {struct_name}")
                c_type = _normalize_c_type(scalar_match.group(1) + scalar_match.group(2))
                fname = scalar_match.group(3)
                fields.append(StructField(name=fname, c_type=c_type, array_len=None))
        structs.append(StructDef(name=struct_name, fields=tuple(fields)))
    return tuple(structs)


def _parse_param(raw: str) -> FuncParam:
    s = " ".join(raw.split())
    m = re.match(r"^(.+?)\s*(\**)\s*(\w+)$", s)
    if not m:
        raise ValueError(f"Could not parse C function parameter '{raw}'")
    c_type = _normalize_c_type(m.group(1) + m.group(2))
    name = m.group(3)
    return FuncParam(name=name, c_type=c_type)


def _parse_functions(text: str) -> tuple[FuncDef, ...]:
    clean = _strip_comments(text)
    funcs: list[FuncDef] = []
    fn_pat = re.compile(r"(\w+)\s+EDSAPI\s+(Eds\w+)\s*\(([^;]*)\)\s*;", flags=re.S)
    for m in fn_pat.finditer(clean):
        restype = m.group(1).strip()
        name = m.group(2).strip()
        raw_args = m.group(3).strip()

        if not raw_args or raw_args == "void":
            funcs.append(FuncDef(name=name, restype=restype, params=()))
            continue

        # Handle platform-conditional parameter (EdsCreateFileStreamEx)
        variant_map: dict[str, tuple[int, str]] | None = None
        if "#if" in raw_args:
            cond_pat = re.compile(
                r"#if\s+defined\s+__MACOS__\s*(.*?)\s*"
                r"#elif\s+defined\s+TARGET_OS_LINUX\s*(.*?)\s*"
                r"#else\s*(.*?)\s*#endif",
                flags=re.S,
            )
            cm = cond_pat.search(raw_args)
            if not cm:
                raise ValueError(f"Unsupported #if block in {name}: {raw_args}")
            mac_p = _parse_param(cm.group(1).rstrip(",").strip())
            lin_p = _parse_param(cm.group(2).rstrip(",").strip())
            win_p = _parse_param(cm.group(3).rstrip(",").strip())
            # Use Windows declaration as canonical placeholder in the list and record variants
            replaced = raw_args[: cm.start()] + f"{win_p.c_type} {win_p.name}," + raw_args[cm.end() :]
            param_strs = [p.strip() for p in replaced.split(",") if p.strip()]
            params = tuple(_parse_param(p) for p in param_strs)
            variant_map = {
                "darwin": (0, mac_p.c_type),
                "linux": (0, lin_p.c_type),
                "win32": (0, win_p.c_type),
            }
            funcs.append(
                FuncDef(
                    name=name,
                    restype=restype,
                    params=params,
                    platform_variant_param=variant_map,
                )
            )
            continue

        param_strs = [p.strip() for p in raw_args.split(",") if p.strip()]
        params = tuple(_parse_param(p) for p in param_strs)
        funcs.append(FuncDef(name=name, restype=restype, params=params))

    return tuple(funcs)


def parse_headers(source_description: str, header_texts: dict[str, str]) -> ParsedAbi:
    """Parse EDSDK.h, EDSDKTypes.h, and EDSDKErrors.h into a canonical ParsedAbi."""
    error_constants = _parse_defines(
        header_texts["EDSDKErrors.h"],
        prefixes=("EDS_",),
        env={},
    )
    type_constants = _parse_defines(
        header_texts["EDSDKTypes.h"],
        prefixes=(
            "EDS_MAX_NAME",
            "EDS_TRANSFER_BLOCK_SIZE",
            "kEdsPropID_",
            "kEdsCameraCommand_",
            "kEdsCameraStatusCommand_",
            "kEdsPropertyEvent_",
            "kEdsObjectEvent_",
            "kEdsStateEvent_",
        ),
        env=error_constants,
    )
    enums = _parse_enums(header_texts["EDSDKTypes.h"], env={**error_constants, **type_constants})
    structs = _parse_structs(header_texts["EDSDKTypes.h"], env={**error_constants, **type_constants})
    functions = _parse_functions(header_texts["EDSDK.h"])
    return ParsedAbi(
        source_description=source_description,
        error_constants=error_constants,
        constants=type_constants,
        enums=enums,
        structs=structs,
        functions=functions,
    )
