"""Single-sourced Canon EDSDK APEX property code tables (ISO, Av, Tv).

Every encode helper refuses unknown values by name (RefusalError) rather than
silently snapping to a nearby stop. Decode helpers return canonical human-readable
strings or None for unmapped/camera-specific codes.
"""

from __future__ import annotations

from edsdk_bridge.errors import RefusalError

# Canon EDSDK ISO speed APEX codes (kEdsPropID_ISOSpeed)
ISO_TO_CODE: dict[str, int] = {
    "Auto": 0x00000000,
    "6": 0x00000028,
    "12": 0x00000030,
    "25": 0x00000038,
    "50": 0x00000040,
    "100": 0x00000048,
    "125": 0x0000004B,
    "160": 0x0000004D,
    "200": 0x00000050,
    "250": 0x00000053,
    "320": 0x00000055,
    "400": 0x00000058,
    "500": 0x0000005B,
    "640": 0x0000005D,
    "800": 0x00000060,
    "1000": 0x00000063,
    "1250": 0x00000065,
    "1600": 0x00000068,
    "2000": 0x0000006B,
    "2500": 0x0000006D,
    "3200": 0x00000070,
    "4000": 0x00000073,
    "5000": 0x00000075,
    "6400": 0x00000078,
    "8000": 0x0000007B,
    "10000": 0x0000007D,
    "12800": 0x00000080,
    "16000": 0x00000083,
    "20000": 0x00000085,
    "25600": 0x00000088,
    "32000": 0x0000008B,
    "40000": 0x0000008D,
    "51200": 0x00000090,
    "64000": 0x00000093,
    "80000": 0x00000095,
    "102400": 0x00000098,
    "204800": 0x000000A0,
    "409600": 0x000000A8,
}

# Canon EDSDK Aperture (Av) APEX codes (kEdsPropID_Av)
AV_TO_CODE: dict[str, int] = {
    "1.0": 0x08,
    "1.1": 0x0B,
    "1.2": 0x0C,
    "1.4": 0x10,
    "1.6": 0x13,
    "1.8": 0x14,
    "2.0": 0x18,
    "2.2": 0x1B,
    "2.5": 0x1C,
    "2.8": 0x20,
    "3.2": 0x23,
    "3.5": 0x24,
    "4.0": 0x28,
    "4.5": 0x2B,
    "5.0": 0x2D,
    "5.6": 0x30,
    "6.3": 0x33,
    "6.7": 0x34,
    "7.1": 0x35,
    "8.0": 0x38,
    "9.0": 0x3B,
    "9.5": 0x3C,
    "10": 0x3D,
    "11": 0x40,
    "13": 0x43,
    "14": 0x45,
    "16": 0x48,
    "18": 0x4B,
    "19": 0x4C,
    "20": 0x4D,
    "22": 0x50,
    "25": 0x53,
    "27": 0x54,
    "29": 0x55,
    "32": 0x58,
    "36": 0x5B,
    "38": 0x5C,
    "40": 0x5D,
    "45": 0x60,
    "51": 0x63,
    "54": 0x64,
    "57": 0x65,
    "64": 0x68,
}

# Canon EDSDK Shutter Speed (Tv) APEX codes (kEdsPropID_Tv)
TV_TO_CODE: dict[str, int] = {
    "Bulb": 0x0C,
    "30": 0x10,
    "25": 0x13,
    "20": 0x14,
    "15": 0x18,
    "13": 0x1B,
    "10": 0x1C,
    "8": 0x20,
    "6": 0x23,
    "5": 0x25,
    "4": 0x28,
    "3.2": 0x2B,
    "3": 0x2C,
    "2.5": 0x2D,
    "2": 0x30,
    "1.6": 0x33,
    "1.5": 0x34,
    "1.3": 0x35,
    "1": 0x38,
    "0.8": 0x3B,
    "0.7": 0x3C,
    "0.6": 0x3D,
    "0.5": 0x40,
    "0.4": 0x43,
    "0.3": 0x44,
    "1/4": 0x48,
    "1/5": 0x4B,
    "1/6": 0x4C,
    "1/8": 0x50,
    "1/10": 0x53,
    "1/13": 0x55,
    "1/15": 0x58,
    "1/20": 0x5B,
    "1/25": 0x5D,
    "1/30": 0x60,
    "1/40": 0x63,
    "1/45": 0x64,
    "1/50": 0x65,
    "1/60": 0x68,
    "1/80": 0x6B,
    "1/90": 0x6C,
    "1/100": 0x6D,
    "1/125": 0x70,
    "1/160": 0x73,
    "1/180": 0x74,
    "1/200": 0x75,
    "1/250": 0x78,
    "1/320": 0x7B,
    "1/350": 0x7C,
    "1/400": 0x7D,
    "1/500": 0x80,
    "1/640": 0x83,
    "1/750": 0x84,
    "1/800": 0x85,
    "1/1000": 0x88,
    "1/1250": 0x8B,
    "1/1500": 0x8C,
    "1/1600": 0x8D,
    "1/2000": 0x90,
    "1/2500": 0x93,
    "1/3000": 0x94,
    "1/3200": 0x95,
    "1/4000": 0x98,
    "1/5000": 0x9B,
    "1/6000": 0x9C,
    "1/6400": 0x9D,
    "1/8000": 0xA0,
    "1/16000": 0xA8,
}

CODE_TO_ISO: dict[int, str] = {v: k for k, v in ISO_TO_CODE.items()}
CODE_TO_AV: dict[int, str] = {v: k for k, v in AV_TO_CODE.items()}
CODE_TO_TV: dict[int, str] = {v: k for k, v in TV_TO_CODE.items()}


def encode_iso(value: int | str) -> int:
    key = str(value).strip()
    if key.lower() == "auto":
        key = "Auto"
    if key in ISO_TO_CODE:
        return ISO_TO_CODE[key]
    raise RefusalError(
        f"Unsupported ISO value '{value}'.",
        capability="iso",
        requested=value,
        allowed=list(ISO_TO_CODE.keys()),
    )


def decode_iso(code: int) -> str | None:
    return CODE_TO_ISO.get(int(code))


def encode_aperture(value: float | int | str) -> int:
    raw = str(value).strip().lstrip("fF/")
    if raw in AV_TO_CODE:
        return AV_TO_CODE[raw]
    # Normalize e.g. 8 -> "8.0" or 11.0 -> "11"
    try:
        num = float(raw)
    except ValueError:
        num = None
    if num is not None:
        for candidate in (f"{num:.1f}", f"{int(num)}" if num.is_integer() else ""):
            if candidate in AV_TO_CODE:
                return AV_TO_CODE[candidate]
    raise RefusalError(
        f"Unsupported aperture value '{value}'.",
        capability="aperture",
        requested=value,
        allowed=list(AV_TO_CODE.keys()),
    )


def decode_aperture(code: int) -> str | None:
    return CODE_TO_AV.get(int(code))


def encode_shutter(value: str | int | float) -> int:
    raw = str(value).strip().rstrip('"sS')
    if raw.lower() == "bulb":
        return TV_TO_CODE["Bulb"]
    if raw in TV_TO_CODE:
        return TV_TO_CODE[raw]
    raise RefusalError(
        f"Unsupported shutter speed '{value}'.",
        capability="shutter_speed",
        requested=value,
        allowed=list(TV_TO_CODE.keys()),
    )


def decode_shutter(code: int) -> str | None:
    return CODE_TO_TV.get(int(code))
