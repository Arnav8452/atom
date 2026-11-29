#!/usr/bin/env python3
"""Programmatic pixel-art renderer for the `mad-scientist` ("The Mad Scientist") skin.

Dresses Atom V2's cute squishy sky-blue silhouette (`150x120`, `U=2`) as an
eccentric mad scientist:
  - Wild, spiky white Einstein-style hair bursting around the head
  - Oversized burnished brass steampunk goggles pushed up onto his forehead
  - Crisp white lab coat with sleeves and a stitched chest pocket holding
    glowing toxic-green and mint-cyan potion vials
  - Orbiting science particles replacing standard sparkles:
      * Tiny floating molecules (ball-and-bond pixel clusters)
      * Bubbling Erlenmeyer beakers with rising toxic-green/mint bubbles
      * Mini electric lightning sparks in intense/active states

All non-eye outfit/hair/vial/particle colors stay strictly outside Atom's runtime
mood-tint HSV window (`h in [196, 226] and s > 0.35`) and maintain
`max(r, g, b) >= 45` so `recolour()` and `tiltMoodEyes()` work cleanly on all
states without false triggers.

Usage:
  uv run --with pillow python3 tools/render_mad_scientist.py
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FW, FH = 150, 120
U = 2  # 2x2 coarse pixel blocks -> 32x32 sprite grid

RGB = Tuple[int, int, int]
RGBA = Tuple[int, int, int, int]
Cells = Dict[Tuple[int, int], RGB]

# ---------------------------------------------------------------------------
# Base V2 blues (inside h in [197..207] deg so mood tinting works at runtime)
# ---------------------------------------------------------------------------
BODY_BRIGHT: RGB = (40, 186, 248)
BODY_MID: RGB = (34, 158, 226)
BODY_SHADE: RGB = (30, 134, 200)
BODY_OUTLINE: RGB = (32, 108, 168)

EYE_BLACK: RGB = (6, 8, 14)
EYE_GLINT: RGB = (68, 52, 104)

# ---------------------------------------------------------------------------
# Mad Scientist Palette (every RGB outside h in [196..226], s > 0.35; max >= 45)
# ---------------------------------------------------------------------------
PAL: Dict[str, RGB] = {
    # Wild Einstein hair
    "HAIR_HI": (253, 254, 255),
    "HAIR": (234, 240, 250),
    "HAIR_SH": (194, 204, 222),
    "HAIR_OUT": (118, 130, 152),
    # Brass steampunk goggles
    "BRASS_HI": (254, 224, 118),
    "BRASS": (222, 156, 46),
    "BRASS_DK": (156, 98, 28),
    "BRASS_OUT": (88, 56, 28),
    "STRAP": (122, 74, 44),
    "LENS_HI": (182, 255, 232),
    "LENS": (62, 186, 162),
    "LENS_DK": (36, 96, 88),
    # White lab coat
    "COAT_HI": (252, 253, 255),
    "COAT": (232, 238, 248),
    "COAT_SH": (190, 200, 218),
    "COAT_OUT": (112, 124, 148),
    "BTN": (146, 158, 182),
    "POCKET_IN": (166, 178, 200),
    # Glowing potion vials (outside mood-tint range!)
    "GLASS": (214, 242, 248),
    "VIAL_G_HI": (188, 255, 148),
    "VIAL_G": (68, 244, 108),
    "VIAL_G_DK": (36, 172, 68),
    "VIAL_C_HI": (176, 255, 234),
    "VIAL_C": (54, 234, 194),
    "VIAL_C_DK": (34, 154, 132),
    # Orbiting science particle accents
    "SPARK_YEL": (255, 238, 92),
    "SPARK_LIME": (124, 255, 118),
    "SPARK_MINT": (88, 250, 218),
    "MOL_VIOLET": (198, 136, 255),
    "MOL_PINK": (255, 118, 188),
    "MOL_AMBER": (255, 198, 76),
    "BOND": (218, 232, 246),
}

# Electron orbital kinematics (matching Atom's 5 tilted 3D tracks at 0.5x scale)
ELECTRONS: Tuple[Tuple[str, RGB, float, float, float, float, float], ...] = (
    # (name, rgb, tilt_deg, rx_half, ry_half, phi0, wave_x)
    ("green",  (72, 246, 116),  -22.0, 43.0, 14.0, math.radians(140.0), 47.0),
    ("mint",   (64, 238, 202),  +20.0, 41.0, 13.0, math.radians(210.0), 61.0),
    ("violet", (198, 136, 255), -12.0, 45.0, 15.0, math.radians(280.0), 75.0),
    ("amber",  (255, 214, 84),  +16.0, 43.0, 14.0, math.radians(350.0), 89.0),
    ("pink",   (255, 118, 188), -26.0, 41.0, 12.0, math.radians(60.0),  103.0),
)
IDLE_REV = (+1, -1, +1, -1, +1)
THINK_REV = (+1, -1, +1, -1, +1)
THINK_TILTS = (-34.0, +38.0, -18.0, +44.0, -42.0)

_TORSO_ROWS: Dict[int, str] = {
    13: ".....ddddddddddddddddddddd......",
    14: ".....ddbbBBBBBBBBBBBBBBbbdd.....",
    15: ".....dbBBBBBBBBBBBBBBBBBBbd.....",
    16: "....dbbBBBBBBBBBBBBBBBBBBbbd....",
    17: "....dbBBBBBBBBBBBBBBBBBBBBbd....",
    18: "....dbBBBBBBBBBBBBBBBBBBBBbd....",
    19: "....dBBBBBBBBBBBBBBBBBBBBBBd....",
    20: "....dBBBBBBBBBBBBBBBBBBBBBBd....",
    21: "....dBBBBBBBBBBBBBBBBBBBBBBd....",
    22: "....dBBBBBBBBBBBBBBBBBBBBBBd....",
    23: "....dbBBBBBBBBBBBBBBBBBBBBbd....",
    24: "....dbbBBBBBBBBBBBBBBBBBBbbd....",
    25: ".....dbbbbBBBBBBBBBBBBbbbbd.....",
    26: ".....dbbbbbBBBBBBBBBBbbbbbd.....",
    27: "......dbbbbbbbbbbbbbbbbbbd......",
    28: ".......dbbbbSSSSSSSSbbbbd.......",
    29: "........dbbddddddddddbbd........",
}
_TORSO_ROWS[13] = "....." + ("d" * 22) + "....."


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if v < lo else hi if v > hi else v


def _smoothstep(t: float) -> float:
    t = _clamp(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _lerp(a: float, b: float, u: float) -> float:
    return a + (b - a) * u


def _phase_3(f: int, n_in: int, n_loop: int, n_out: int) -> Tuple[str, float]:
    if f < n_in:
        return "in", _smoothstep((f + 1) / max(1, n_in))
    if f < n_in + n_loop:
        return "loop", (f - n_in) / max(1, n_loop)
    out_i = f - n_in - n_loop
    return "out", 1.0 - _smoothstep((out_i + 1) / max(1, n_out))


def _rgb_to_hsv(r: int, g: int, b: int) -> Tuple[float, float, float]:
    mx, mn = max(r, g, b), min(r, g, b)
    d = mx - mn
    h = 0.0
    if d:
        if mx == r:
            h = ((g - b) / d) % 6.0
        elif mx == g:
            h = (b - r) / d + 2.0
        else:
            h = (r - g) / d + 4.0
        h *= 60.0
        if h < 0.0:
            h += 360.0
    return h, (d / mx if mx else 0.0), mx / 255.0


def _hsv_to_rgb(h: float, s: float, v: float) -> RGB:
    c = v * s
    x = c * (1.0 - abs(((h / 60.0) % 2.0) - 1.0))
    m = v - c
    if h < 60:
        rr, gg, bb = c, x, 0.0
    elif h < 120:
        rr, gg, bb = x, c, 0.0
    elif h < 180:
        rr, gg, bb = 0.0, c, x
    elif h < 240:
        rr, gg, bb = 0.0, x, c
    elif h < 300:
        rr, gg, bb = x, 0.0, c
    else:
        rr, gg, bb = c, 0.0, x
    return (
        max(0, min(255, round((rr + m) * 255))),
        max(0, min(255, round((gg + m) * 255))),
        max(0, min(255, round((bb + m) * 255))),
    )


def _tint_rgb(rgb: RGB, mood: Optional[str], amount: float = 1.0) -> RGB:
    if not mood or amount <= 0.0:
        return rgb
    h, s, v = _rgb_to_hsv(*rgb)
    if not (196.0 <= h <= 226.0 and s > 0.35):
        return rgb
    if mood == "sad":
        th, ts, tv = 215.0, s * 0.42, v * 0.78
    elif mood == "tired":
        th, ts, tv = 216.0, s * 0.52, v * 0.68
    elif mood == "closed":
        th, ts, tv = 220.0, s * 0.48, v * 0.48
    elif mood == "canceled":
        th, ts, tv = 212.0, s * 0.56, v * 0.84
    elif mood == "error":
        th, ts, tv = 12.0, min(1.0, s * 1.04), min(1.0, v * 0.96)
    elif mood == "happy":
        th, ts, tv = 192.0, min(1.0, s * 1.04), min(1.0, v * 1.06)
    else:
        return rgb
    nh = h + (((th - h + 540.0) % 360.0) - 180.0) * amount
    nh %= 360.0
    return _hsv_to_rgb(nh, _lerp(s, ts, amount), _lerp(v, tv, amount))


def validate_palettes() -> None:
    """Assert every outfit/particle RGB is safe from mood recolour() and tiltMoodEyes()."""
    for name, (r, g, b) in PAL.items():
        h, s, _ = _rgb_to_hsv(r, g, b)
        if 196.0 <= h <= 226.0 and s > 0.35:
            raise AssertionError(f"PAL[{name!r}]={(r, g, b)} falls inside mood tint range (h={h:.1f}, s={s:.2f})")
        if max(r, g, b) < 45:
            raise AssertionError(f"PAL[{name!r}]={(r, g, b)} too dark (max < 45), risks tiltMoodEyes false match")


def _row_y(row: int, squash: int) -> int:
    return row + squash if row < 25 else row


def _dim_closed(rgb: RGB) -> RGB:
    return (max(0, round(rgb[0] * 0.72)), max(0, round(rgb[1] * 0.72)), max(0, round(rgb[2] * 0.72)))


def _apply_shimmer(cells: Cells, u: Optional[float]) -> None:
    if u is None:
        return
    edge = _smoothstep(u / 0.12) * _smoothstep((1.0 - u) / 0.12)
    if edge <= 0.0:
        return
    wave_pos = -0.25 + 1.5 * u
    for (c, yr), val in list(cells.items()):
        if max(val) >= 50:
            sh = math.exp(-((((c - 2) / 29.0) - wave_pos) / 0.16) ** 2) * edge
            if sh > 0.02:
                cells[(c, yr)] = (
                    min(255, round(val[0] + (255 - val[0]) * 0.44 * sh)),
                    min(255, round(val[1] + (255 - val[1]) * 0.44 * sh)),
                    min(255, round(val[2] + (255 - val[2]) * 0.44 * sh)),
                )


def _arm_cells(mode: str, side: str) -> List[Tuple[int, int, str]]:
    if mode == "rest":
        pts = [
            (3, 20, "d"), (2, 21, "d"), (3, 21, "B"),
            (1, 22, "d"), (2, 22, "B"), (3, 22, "B"),
            (1, 23, "d"), (2, 23, "b"), (3, 23, "b"),
            (2, 24, "d"), (3, 24, "d"),
        ]
    elif mode == "raise":
        pts = [
            (2, 18, "d"), (3, 18, "d"),
            (1, 19, "d"), (2, 19, "B"), (3, 19, "B"), (4, 19, "d"),
            (1, 20, "d"), (2, 20, "B"), (3, 20, "B"), (4, 20, "b"),
            (2, 21, "d"), (3, 21, "b"), (4, 21, "d"),
        ]
    elif mode == "wave":
        pts = [
            (1, 16, "d"), (2, 16, "d"),
            (0, 17, "d"), (1, 17, "B"), (2, 17, "B"), (3, 17, "d"),
            (0, 18, "d"), (1, 18, "B"), (2, 18, "B"), (3, 18, "b"),
            (1, 19, "d"), (2, 19, "d"), (3, 19, "b"), (4, 19, "d"),
        ]
    elif mode == "tense":
        pts = [
            (2, 20, "d"), (3, 20, "d"),
            (1, 21, "d"), (2, 21, "B"), (3, 21, "B"),
            (1, 22, "d"), (2, 22, "B"), (3, 22, "b"),
            (2, 23, "d"), (3, 23, "d"),
        ]
    elif mode == "droop":
        pts = [
            (3, 21, "d"), (2, 22, "d"), (3, 22, "B"),
            (2, 23, "d"), (3, 23, "b"), (3, 24, "d"), (4, 24, "d"),
        ]
    else:
        pts = []
    return pts if side == "l" else [(31 - col, row, ch) for col, row, ch in pts]


# ---------------------------------------------------------------------------
# Mad Scientist Layer Builders (32x32 grid)
# ---------------------------------------------------------------------------

def _paint_rows(
    dst: Cells,
    rows: Dict[int, str],
    pal: Dict[str, RGB],
    squash: int,
    *,
    x0: int = 0,
    dx: int = 0,
    dy: int = 0,
    mirror: bool = False,
) -> None:
    for r, line in rows.items():
        yr = _row_y(r, squash) + dy
        for i, ch in enumerate(line):
            if ch == ".":
                continue
            col = pal[ch]
            c = x0 + i + dx
            dst[(c, yr)] = col
            if mirror:
                dst[(31 - (x0 + i) + dx, yr)] = col


# Wild Einstein Hair (symmetric base + asymmetric unruly cowlicks on top)
_HAIR_BACK_NORMAL: Dict[int, str] = {
    -1: "........o........o..............",
    0: ".......oHo..oo..oHo...o.........",
    1: "...o...oHHooHHooHHHo.oHo........",
    2: "..oHo..oHHHHHHHHHHHo.oHo...o....",
    3: "..oHHooHHHHHHHHHHHHHoHHo..oHo...",
    4: ".oHHHHHHHHHHHHHHHHHHHHHHooHHo...",
    5: ".oHHHHHHHHHHHHHHHHHHHHHHHHHHo...",
    6: ".ooHHHHHHHHHHHHHHHHHHHHHHHHoo...",
    7: "..oHHHHHHHHHHHHHHHHHHHHHHHHHo...",
    8: "..oHHHHHHHHHHHHHHHHHHHHHHHHHo...",
    9: ".ooHHHHHHHHHHHHHHHHHHHHHHHHHoo..",
    10: "oHSHHHHHHHHHHHHHHHHHHHHHHHHHSHo.",
    11: "oHSHSHHHHHHHHHHHHHHHHHHHHHSHSHo.",
    12: "ooSSHHHHHHHHHHHHHHHHHHHHHHSSSo..",
    13: ".ooSSHHHHHHHHHHHHHHHHHHHHSSSo...",
    14: "..ooSSo................oSSoo....",
    15: "...ooo..................ooo.....",
}

_HAIR_BACK_SPIKY: Dict[int, str] = {
    -2: "....o.......o.......o......o....",
    -1: "...oHo..o..oHo..o..oHo....oHo...",
    0: "..oHHo.oHooHHHo.oHoHHHo..oHHo...",
    1: ".oHHHHooHHHHHHHoHHHHHHHo.oHHo...",
    2: ".oHHHHHHHHHHHHHHHHHHHHHHooHHHo..",
    3: "oHHHHHHHHHHHHHHHHHHHHHHHHHHHHo..",
    4: "oSHHHHHHHHHHHHHHHHHHHHHHHHHHHHo.",
    5: "oSHHHHHHHHHHHHHHHHHHHHHHHHHHSHo.",
    6: ".oHHHHHHHHHHHHHHHHHHHHHHHHHHSHo.",
    7: ".oHHHHHHHHHHHHHHHHHHHHHHHHHHHo..",
    8: "oSHHHHHHHHHHHHHHHHHHHHHHHHHHHSo.",
    9: "oSSHHHHHHHHHHHHHHHHHHHHHHHHHSSo.",
    10: "oSSHHHHHHHHHHHHHHHHHHHHHHHHHSSo.",
    11: "ooSSHHHHHHHHHHHHHHHHHHHHHHHSSoo.",
    12: ".ooSSHHHHHHHHHHHHHHHHHHHHHSSoo..",
    13: "..ooSSo.................oSSoo...",
    14: "...ooo...................ooo....",
}

_HAIR_BACK_DROOP: Dict[int, str] = {
    1: ".......ooo....oooo..............",
    2: "......oHHHo..oHHHHo.............",
    3: "....ooHHHHHooHHHHHHoo...........",
    4: "...oHHHHHHHHHHHHHHHHHo..........",
    5: "..oHHHHHHHHHHHHHHHHHHHo.........",
    6: "..oSHHHHHHHHHHHHHHHHHSHo........",
    7: "..oSHHHHHHHHHHHHHHHHHSHo........",
    8: "..oSSHHHHHHHHHHHHHHHHSSo........",
    9: ".ooSSHHHHHHHHHHHHHHHHSSoo.......",
    10: ".oSSSHHHHHHHHHHHHHHHSSSSo.......",
    11: ".oSSSHHHHHHHHHHHHHHHSSSSo.......",
    12: ".ooSSSHHHHHHHHHHHHHHSSSoo.......",
    13: "..ooSSo............oSSoo........",
    14: "...ooo..............ooo.........",
}

# Wild white bangs / stray tufts spilling above the brass goggles (head front)
_HAIR_TUFT_TOP: Dict[int, str] = {
    2: "...........W....W...............",
    3: "........WW.HW..WH..W............",
    4: ".......oHWWHHWWWHHWo............",
    5: "......oHHHHHHHHHHHHHo...........",
    6: ".....oSHHHHHHHHHHHHSHo..........",
}

# Side Einstein tufts curling around temples beside goggles (cols 2..6 & 25..29)
_HAIR_SIDES: Dict[int, str] = {
    9: ".oHHHo",
    10: "oHHHHo",
    11: "oHSHHo",
    12: "oSSHo.",
    13: ".ooo..",
}

# Oversized Brass Steampunk Goggles pushed up on forehead (rows 7..13)
# Clean gleaming teal-emerald lenses (`L`/`h`/`d`) inside burnished brass rings (`B`/`H`/`D`).
_GOGGLES_FULL: Dict[int, str] = {
    7:  ".......oooooo......oooooo.......",
    8:  "......oBHHHHBo....oBHHHHBo......",
    9:  ".....oBHLLLLBBo..oBBLLLLBHo.....",
    10: "....sBBLhLLdLBooooBLhLLdLBBs....",
    11: "....sBBLdLLddBoBBoBLdLLddBBs....",
    12: ".....oBDDDDDBo....oBDDDDDBo.....",
    13: "......ooooooo......ooooooo......",
}

# Crisp White Lab Coat (standing pose, rows 18..29)
# Clean V-neck lapels converging at cols 14..17, buttoned center placket, soft hem shadow.
_LAB_COAT: Dict[int, str] = {
    18: "...oo......................oo...",
    19: "...oCCo..................oCCo...",
    20: "...oCHCo................oCHCo...",
    21: "...oCCHCo..............oCHCCo...",
    22: "...oCCCHCo............oCHCCCo...",
    23: "...oCCCCHCHooooooooooHCHCCCCo...",
    24: "...oCCCCCCCCHCCBBCCCHCCCCCCCo...",
    25: "....oCCCCCCCCCCCCCCCHCCCCCCo....",
    26: "....oCCCCCCCCCCBBCCCCCCCCCCo....",
    27: ".....oCSSCCCCCCCCCCCCCCSSCo.....",
    28: ".....oCSSSCCCCCCCCCCCCSSSCo.....",
    29: "......ooooSSSSSSSSSSSSoooo......",
}


def _build_mad_cells(
    *,
    arm_l: str = "rest",
    arm_r: str = "rest",
    leg_l: str = "stand",
    leg_r: str = "stand",
    include_legs: bool = True,
    hair_mode: str = "normal",
    eyes: str = "open",
    mood_tint: Optional[str] = None,
    mood_amt: float = 1.0,
    squash: int = 0,
    shimmer_u: Optional[float] = None,
    vial_bubble: int = 0,
    sleeping: bool = False,
    soot_right: bool = False,
    soot_blink: bool = False,
) -> Cells:
    """Construct the 32x32 pixel cells for The Mad Scientist."""
    hair_pal = {"o": PAL["HAIR_OUT"], "H": PAL["HAIR"], "W": PAL["HAIR_HI"], "S": PAL["HAIR_SH"]}
    gog_pal = {
        "o": PAL["BRASS_OUT"], "B": PAL["BRASS"], "H": PAL["BRASS_HI"], "D": PAL["BRASS_DK"],
        "s": PAL["STRAP"], "L": PAL["LENS"], "h": PAL["LENS_HI"], "d": PAL["LENS_DK"],
    }
    coat_pal = {
        "o": PAL["COAT_OUT"], "C": PAL["COAT"], "H": PAL["COAT_HI"],
        "S": PAL["COAT_SH"], "B": PAL["BTN"],
    }
    body_map = {"B": BODY_BRIGHT, "b": BODY_MID, "S": BODY_SHADE, "d": BODY_OUTLINE}

    # 1. Back layer: wild white Einstein hair halo behind head
    back: Cells = {}
    hair_art = _HAIR_BACK_SPIKY if hair_mode == "spiky" else (_HAIR_BACK_DROOP if hair_mode == "droop" else _HAIR_BACK_NORMAL)
    _paint_rows(back, hair_art, hair_pal, squash)

    # 2. Base V2 body (blue torso + stubby legs + arms)
    body: Cells = {}
    for row, line in _TORSO_ROWS.items():
        y = _row_y(row, squash)
        for col, ch in enumerate(line):
            if ch in body_map:
                body[(col, y)] = body_map[ch]

    if include_legs:
        def _draw_leg(cols: Tuple[int, int, int, int], mode: str) -> None:
            c0, c1, c2, c3 = cols
            if mode == "tuck":
                return
            if mode == "half":
                for c in cols:
                    body[(c, 30)] = BODY_OUTLINE
                return
            dy = -1 if mode in ("kick", "hop", "kick_out") else 0
            dx = -1 if (mode == "kick_out" and c0 < 15) else (1 if (mode == "kick_out" and c0 > 15) else 0)
            body[(c0 + dx, 30 + dy)] = BODY_OUTLINE
            body[(c1 + dx, 30 + dy)] = BODY_MID
            body[(c2 + dx, 30 + dy)] = BODY_MID
            body[(c3 + dx, 30 + dy)] = BODY_OUTLINE
            body[(c1 + dx, 31 + dy)] = BODY_OUTLINE
            body[(c2 + dx, 31 + dy)] = BODY_OUTLINE

        _draw_leg((10, 11, 12, 13), leg_l)
        _draw_leg((18, 19, 20, 21), leg_r)

    limbs: Cells = {}
    for col, row, ch in _arm_cells(arm_l, "l") + _arm_cells(arm_r, "r"):
        limbs[(col, _row_y(row, squash))] = body_map[ch]

    if mood_tint:
        for k, val in list(body.items()):
            body[k] = _tint_rgb(val, mood_tint, mood_amt)
        for k, val in list(limbs.items()):
            limbs[k] = _tint_rgb(val, mood_tint, mood_amt)

    # 3. Front layer: white lab coat + stitched pocket + glowing potion vials
    front: Cells = {}
    _paint_rows(front, _LAB_COAT, coat_pal, squash)

    # Potion vials tucked into right-chest pocket (cols 19..24, rows 21..27)
    # Two vials poking out of pocket top (rows 21..24), pocket pouch covering rows 25..27
    vial_cells: Dict[Tuple[int, int], RGB] = {
        # Glass cork/rim
        (20, 21): PAL["GLASS"], (21, 21): PAL["GLASS"],
        (23, 21): PAL["GLASS"], (24, 21): PAL["GLASS"],
        # Left vial: glowing toxic green
        (20, 22): PAL["VIAL_G_HI"] if vial_bubble == 0 else PAL["VIAL_G"],
        (21, 22): PAL["VIAL_G"],
        (20, 23): PAL["VIAL_G"],
        (21, 23): PAL["VIAL_G_HI"] if vial_bubble == 1 else PAL["VIAL_G_DK"],
        (20, 24): PAL["VIAL_G_DK"],
        (21, 24): PAL["VIAL_G"],
        # Divider glass
        (22, 22): PAL["COAT_OUT"], (22, 23): PAL["COAT_OUT"], (22, 24): PAL["COAT_OUT"],
        # Right vial: glowing mint-cyan
        (23, 22): PAL["VIAL_C_HI"] if vial_bubble == 1 else PAL["VIAL_C"],
        (24, 22): PAL["VIAL_C"],
        (23, 23): PAL["VIAL_C"],
        (24, 23): PAL["VIAL_C_HI"] if vial_bubble == 0 else PAL["VIAL_C_DK"],
        (23, 24): PAL["VIAL_C_DK"],
        (24, 24): PAL["VIAL_C"],
        # Stitched pocket rim & pouch below
        (19, 24): PAL["COAT_OUT"], (25, 24): PAL["COAT_OUT"],
        (19, 25): PAL["COAT_OUT"], (20, 25): PAL["POCKET_IN"], (21, 25): PAL["POCKET_IN"],
        (22, 25): PAL["POCKET_IN"], (23, 25): PAL["POCKET_IN"], (24, 25): PAL["POCKET_IN"], (25, 25): PAL["COAT_OUT"],
        (19, 26): PAL["COAT_OUT"], (20, 26): PAL["COAT_SH"], (21, 26): PAL["COAT"],
        (22, 26): PAL["COAT"], (23, 26): PAL["COAT"], (24, 26): PAL["COAT_SH"], (25, 26): PAL["COAT_OUT"],
        (20, 27): PAL["COAT_OUT"], (21, 27): PAL["COAT_OUT"], (22, 27): PAL["COAT_OUT"],
        (23, 27): PAL["COAT_OUT"], (24, 27): PAL["COAT_OUT"],
    }
    for (vc, vr), vcol in vial_cells.items():
        front[(vc, _row_y(vr, squash))] = vcol

    # 4. Headpiece layer: stray white hair tuft + oversized brass steampunk goggles + side hair tufts
    head: Cells = {}
    _paint_rows(head, _HAIR_TUFT_TOP, hair_pal, squash)
    _paint_rows(head, _GOGGLES_FULL, gog_pal, squash)
    _paint_rows(head, _HAIR_SIDES, hair_pal, squash, x0=1, mirror=True)
    _apply_shimmer(head, shimmer_u)

    # 5. Composite layers, then limbs + coat sleeves, then eyes last
    out: Cells = {}
    for layer in (back, body, front, head):
        for k, col in layer.items():
            out[k] = _dim_closed(col) if (sleeping and layer is not body) else col

    # Paint limbs & add crisp white lab-coat sleeves on inner/upper arm pixels
    out.update(limbs)
    for left in (True, False):
        ax, ay = (4.5 if left else 26.5), 21.5 + squash
        arm_pts = [k for k in limbs if k[1] < 26 + squash and (k[0] < 8 if left else k[0] > 23)]
        if not arm_pts:
            continue
        dists = {k: math.hypot(k[0] - ax, k[1] - ay) for k in arm_pts}
        cutoff = sorted(dists.values())[len(arm_pts) // 2]
        for k in arm_pts:
            if dists[k] < cutoff:
                v = limbs[k]
                # Compare against tinted body outline/bright/mid
                is_out = (v == _tint_rgb(BODY_OUTLINE, mood_tint, mood_amt))
                is_hi = (v == _tint_rgb(BODY_BRIGHT, mood_tint, mood_amt))
                col = PAL["COAT_OUT"] if is_out else (PAL["COAT_HI"] if is_hi else PAL["COAT"])
                out[k] = _dim_closed(col) if sleeping else col

    # Optional half-face charcoal soot blast on viewer's right side (for `error` aftermath)
    if soot_right:
        for (c, r), col in list(out.items()):
            # Organic jagged soot boundary meandering around col 15..16
            edge_c = 15 + ((r * 3 + (r // 2)) % 2)
            if c > edge_c:
                # Keep subtle eerie green vial glow peeking through pocket soot
                if col in (PAL["VIAL_G"], PAL["VIAL_G_HI"], PAL["VIAL_C"], PAL["VIAL_C_HI"]):
                    out[(c, r)] = (round(col[0] * 0.65), round(col[1] * 0.65), round(col[2] * 0.65))
                elif r >= 13 and 14 <= r <= 20 and c <= 26:
                    # Deep charcoal soot directly across right half of face
                    out[(c, r)] = (48, 44, 52) if (c + r) % 3 != 0 else (62, 56, 68)
                else:
                    # Singed/smoked hair, goggle, and lab coat on right half
                    out[(c, r)] = (max(48, round(col[0] * 0.48)), max(44, round(col[1] * 0.45)), max(52, round(col[2] * 0.50)))
            elif c == edge_c:
                # Dusty smudge border down center of face & coat
                out[(c, r)] = (max(64, round(col[0] * 0.68)), max(60, round(col[1] * 0.66)), max(70, round(col[2] * 0.70)))

    # 6. Eyes (always jet-black/glint on top, rows 14..18)
    ey = 15 + squash
    if eyes == "soot_shock":
        # Left eye (clean blue half): stunned wide O eye
        for dr in range(3):
            for dc in range(3):
                if dr == 1 and dc == 1:
                    out[(10 + dc, ey + dr)] = (248, 250, 255)
                else:
                    out[(10 + dc, ey + dr)] = EYE_BLACK
        # Right eye (soot-blackened half): bright white cartoon blinking eye!
        if soot_blink:
            for dc in range(3):
                out[(19 + dc, ey + 1)] = (248, 250, 255)
        else:
            for dr in range(3):
                for dc in range(3):
                    out[(19 + dc, ey + dr)] = EYE_BLACK if (dr == 1 and dc == 1) else (248, 250, 255)
    elif eyes in ("open", "look_ur", "look_ul", "look_r", "look_l", "look_d"):
        ox_e = 1 if eyes in ("look_ur", "look_r") else (-1 if eyes in ("look_ul", "look_l") else 0)
        oy_e = -1 if eyes in ("look_ur", "look_ul") else (1 if eyes == "look_d" else 0)
        for base_c in (10 + ox_e, 19 + ox_e):
            for dr in range(3):
                for dc in range(3):
                    out[(base_c + dc, ey + oy_e + dr)] = EYE_GLINT if ((dr == 0 and dc == 2) or (dr == 2 and dc == 0)) else EYE_BLACK
    elif eyes == "blink":
        for base_c in (10, 19):
            for dc in range(3):
                out[(base_c + dc, ey + 1)] = EYE_BLACK
    elif eyes == "sleep":
        for base_c in (10, 19):
            out[(base_c, ey + 1)] = EYE_BLACK
            out[(base_c + 1, ey + 2)] = EYE_BLACK
            out[(base_c + 2, ey + 1)] = EYE_BLACK
    elif eyes == "tired":
        for base_c in (10, 19):
            for dc in range(3):
                out[(base_c + dc, ey + 1)] = EYE_BLACK
                out[(base_c + dc, ey + 2)] = EYE_BLACK
    elif eyes == "happy":
        for base_c in (10, 19):
            out[(base_c, ey + 2)] = EYE_BLACK
            out[(base_c + 1, ey + 1)] = EYE_BLACK
            out[(base_c + 2, ey + 2)] = EYE_BLACK
    elif eyes == "angry":
        out[(10, ey)] = EYE_BLACK
        out[(10, ey + 1)] = EYE_BLACK
        out[(10, ey + 2)] = EYE_GLINT
        out[(11, ey + 1)] = EYE_BLACK
        out[(11, ey + 2)] = EYE_BLACK
        out[(12, ey + 1)] = EYE_BLACK
        out[(12, ey + 2)] = EYE_BLACK
        out[(21, ey)] = EYE_BLACK
        out[(21, ey + 1)] = EYE_BLACK
        out[(21, ey + 2)] = EYE_GLINT
        out[(20, ey + 1)] = EYE_BLACK
        out[(20, ey + 2)] = EYE_BLACK
        out[(19, ey + 1)] = EYE_BLACK
        out[(19, ey + 2)] = EYE_BLACK
    elif eyes == "sad":
        out[(10, ey + 1)] = EYE_BLACK
        out[(10, ey + 2)] = EYE_BLACK
        out[(11, ey + 1)] = EYE_BLACK
        out[(11, ey + 2)] = EYE_BLACK
        out[(12, ey)] = EYE_BLACK
        out[(12, ey + 1)] = EYE_BLACK
        out[(19, ey)] = EYE_BLACK
        out[(19, ey + 1)] = EYE_BLACK
        out[(20, ey + 1)] = EYE_BLACK
        out[(20, ey + 2)] = EYE_BLACK
        out[(21, ey + 1)] = EYE_BLACK
        out[(21, ey + 2)] = EYE_BLACK
    elif eyes == "error":
        for base_c in (10, 19):
            out[(base_c, ey)] = EYE_BLACK
            out[(base_c + 2, ey)] = EYE_BLACK
            out[(base_c + 1, ey + 1)] = EYE_BLACK
            out[(base_c, ey + 2)] = EYE_BLACK
            out[(base_c + 2, ey + 2)] = EYE_BLACK
    elif eyes == "wide":
        for base_c in (10, 19):
            for dr in range(3):
                for dc in range(3):
                    if dr != 1 or dc != 1:
                        out[(base_c + dc, ey + dr)] = EYE_BLACK

    return out


# 3/4 sitting typing silhouette (blue torso + legs + paws, adapted from V2)
_SITTING_TORSO: Tuple[str, ...] = (
    "....................................",  # 00
    "....................................",  # 01
    "....................................",  # 02
    "....................................",  # 03
    "....................................",  # 04
    "....................................",  # 05
    "....................................",  # 06
    "....................................",  # 07
    "....................................",  # 08
    "....................................",  # 09
    "....................................",  # 10
    "....................................",  # 11
    ".................dddddddd...........",  # 12
    "............ddddbBBBBBBBBbd.........",  # 13
    ".........dddbBBBBBBBBBBBBBBbd.......",  # 14
    "........dBBBBBBBBBBBBBBBBBBBBd......",  # 15
    ".......dBBBBBBBBBBBBBBBBBBBBBd......",  # 16
    ".......dbBBBBBBBBBBBBBBBBBBBBd......",  # 17
    "......dbbBBBBBBBBBBBBBBBBBBBBd......",  # 18
    "......dbbBBBBBBBBBBBBBBBBBBBBd......",  # 19
    "......dbbBBBBBBBBBBBBBBBBBBBd.......",  # 20
    "......dbbBBBBBBBBBBBBBBBBBBd........",  # 21
    "......dbbbbBBBBBBBBBBBBBBBBd........",  # 22
    ".......dbbbbBBBBBBBBBBBBBBd.........",  # 23
    ".......dbbbbBBBBBBdddddd............",  # 24
    "........ddbbbbbdd...................",  # 25
    ".........dddbbbBbd..................",  # 26
    "...........ddbbBbd..................",  # 27
    ".............ddbbd..................",  # 28
    "..............ddd...................",  # 29
)

_SITTING_HAIR_BACK: Dict[int, str] = {
    0: ".........o....o.....................",
    1: "........oHo..oHo....o...............",
    2: ".....o..oHHooHHHo..oHo..............",
    3: "....oHooHHHHHHHHHooHHHo.............",
    4: "...oHHHHHHHHHHHHHHHHHHHHo...........",
    5: "..oSHHHHHHHHHHHHHHHHHHHHHo..........",
    6: ".oSSHHHHHHHHHHHHHHHHHHHHHHSo........",
    7: ".oSSHHHHHHHHHHHHHHHHHHHHHHHSo.......",
    8: "..oSSHHHHHHHHHHHHHHHHHHHHHHHo.......",
    9: ".oSSHHHHHHHHHHHHHHHHHHHHHHHHSo......",
    10: ".oSSHHHHHHHHHHHHHHHHHHHHHHHHo.......",
    11: ".ooSSHHHHHHHHHHHHHHHHHHHHHSSo.......",
    12: "..ooSSHHHHHHHHHHHHHHHHHHHHSo........",
    13: "...ooSSSHHHHHHHHHHHHHHHHSSo.........",
    14: "....oooSSSoooooooooooSSSoo..........",
    15: "......ooo..............oo...........",
}

# Foreground hair crown & sideburns painted ON TOP OF sitting head (cols 6..27, rows 0..13)
_SITTING_HAIR_TOP: Dict[int, str] = {
    0: ".........o....o.....................",
    1: "........oHo..oHo....o...............",
    2: ".....o..oHHooHHHo..oHo..............",
    3: "....oHooHHHHHHHHHooHHHo.............",
    4: "...oHHHHHHHHHHHHHHHHHHHHo...........",
    5: "..oSHHHHHHHHHHHHHHHHHHHHHo..........",
    6: "..oSHHHHHHHHHHHHHHHHHHHHHHSo........",
    7: "..oSHHHHHH..........HHHHHHSo........",
    8: "..oSSHHHH.............HHHHSo........",
    9: "..oSSHH.................HHSo........",
    10: "..oSSH....................So........",
    11: "..ooSH....................oo........",
    12: "...ooS..............................",
}

_SITTING_GOGGLES: Dict[int, str] = {
    7:  ".........ooooo...ooooo..............",
    8:  "........oBHHHBo.oBHHHBo.............",
    9:  ".......oBHLLLBBoBBLLLBHo............",
    10: "......sBBLhLdLBoBLhLdLBs............",
    11: ".......oBDDDDBo.oBDDDDBo............",
    12: "........oooooo...oooooo.............",
}

_SITTING_LAPTOP: Tuple[str, ...] = (
    "....................................",
    "....................................",
    "....................................",
    "....................................",
    "....................................",
    "....................................",
    "....................................",
    "....................................",
    "....................................",
    "....................................",
    "....................................",
    "....................................",
    "....................................",
    "....................................",
    "..........................DDDD......",
    ".....................DDDDDLLLLD.....",
    "...................DDLLLLLMMMMD.....",
    "..................DLMMMMMMMMMMD.....",
    "..................DLMMMMMMMMMMD.....",
    "..................DLMMMMMMMMMD......",
    "..................DLMMMMMMGMMD......",
    "..................DLMMMMMGGMMD......",
    "..................DLMMMMMMMMMD......",
    "..........DDDDLLLDLMMMMMMMMMMD......",
    "..........DMLLMMDLMMMMMMMMMMD.......",
    "..........dDDLMDLMMMMDDDDDDd........",
    "............ddddDDDDD...............",
)


def _build_mad_sitting_cells(*, tap_phase: int = 0, blink: bool = False, squash: int = 0) -> Cells:
    body_map = {"B": BODY_BRIGHT, "b": BODY_MID, "d": BODY_OUTLINE}
    hair_pal = {"o": PAL["HAIR_OUT"], "H": PAL["HAIR"], "S": PAL["HAIR_SH"]}
    gog_pal = {"o": PAL["BRASS_OUT"], "B": PAL["BRASS"], "H": PAL["BRASS_HI"], "D": PAL["BRASS_DK"],
               "s": PAL["STRAP"], "L": PAL["LENS"], "h": PAL["LENS_HI"], "d": PAL["LENS_DK"]}

    out: Cells = {}
    _paint_rows(out, _SITTING_HAIR_BACK, hair_pal, squash)

    base: Cells = {}
    for r, line in enumerate(_SITTING_TORSO):
        yr = r + (squash if r < 25 else 0)
        for c, ch in enumerate(line):
            if ch in body_map:
                base[(c, yr)] = body_map[ch]

    # Coat over sitting torso (rows 18..24) + visible glowing green pocket vial on side
    for (c, yr), v in base.items():
        r = yr - (squash if yr - squash < 25 else 0)
        if 18 <= r <= 24:
            if v == BODY_OUTLINE:
                out[(c, yr)] = PAL["COAT_OUT"]
            elif c <= 10:
                out[(c, yr)] = PAL["COAT_SH"]
            else:
                out[(c, yr)] = PAL["COAT_HI"] if v == BODY_BRIGHT else PAL["COAT"]
        else:
            out[(c, yr)] = v

    # Lab coat collar + glowing green pocket vial on sitting torso
    sy = lambda r: r + (squash if r < 25 else 0)
    for c in range(13, 19):
        out[(c, sy(18))] = PAL["COAT_OUT"] if c in (13, 18) else PAL["COAT_HI"]
    out[(10, sy(20))] = PAL["GLASS"]
    out[(10, sy(21))] = PAL["VIAL_G_HI"]
    out[(10, sy(22))] = PAL["VIAL_G"]
    out[(9, sy(22))] = PAL["COAT_OUT"]
    out[(11, sy(22))] = PAL["COAT_OUT"]
    out[(9, sy(23))] = PAL["COAT_OUT"]
    out[(10, sy(23))] = PAL["POCKET_IN"]
    out[(11, sy(23))] = PAL["COAT_OUT"]

    # Hair crown & brass goggles sit firmly ON TOP of Atom's sitting head
    _paint_rows(out, _SITTING_HAIR_TOP, hair_pal, squash)
    _paint_rows(out, _SITTING_GOGGLES, gog_pal, squash)

    # Tapping paws (blue hands poking out of coat cuff)
    p0, p1 = tap_phase % 2, (tap_phase + 1) % 2
    l_y, r_y = 22 + squash + p0, 21 + squash + p1
    for c, r, ch in (
        (13, l_y, "d"), (14, l_y, "B"), (15, l_y, "B"), (15, l_y + 1, "b"), (16, l_y, "d"),
        (17, r_y, "B"), (18, r_y, "B"), (18, r_y + 1, "b"), (19, r_y, "d"),
    ):
        out[(c, r)] = body_map[ch]

    # 3/4 eyes
    if blink:
        for c in (12, 13, 14):
            out[(c, 17 + squash)] = EYE_BLACK
        for c in (19, 20):
            out[(c, 15 + squash)] = EYE_BLACK
    else:
        for dr in range(3):
            for dc in range(3):
                out[(12 + dc, 16 + squash + dr)] = EYE_GLINT if (dr == 0 and dc == 2) else EYE_BLACK
        for dr in range(3):
            for dc in range(2):
                out[(19 + dc, 14 + squash + dr)] = EYE_GLINT if (dr == 0 and dc == 0) else EYE_BLACK
    return out


# ---------------------------------------------------------------------------
# Pure-Pillow Pixel Surface & Drawing Primitives
# ---------------------------------------------------------------------------

def _rgba(rgb: RGB, alpha: float = 1.0) -> RGBA:
    return (rgb[0], rgb[1], rgb[2], max(0, min(255, round(255 * alpha))))


def _rect(img, x: int, y: int, w: int, h: int, color: RGBA) -> None:
    if color[3] <= 0 or w <= 0 or h <= 0:
        return
    from PIL import ImageDraw
    draw = ImageDraw.Draw(img, "RGBA")
    draw.rectangle([x, y, x + w - 1, y + h - 1], fill=color)


def _alpha_rect(img, x: int, y: int, w: int, h: int, color: RGBA) -> None:
    """Alpha-composite a rectangle over `img` without replacing underlying alpha."""
    if color[3] <= 0 or w <= 0 or h <= 0:
        return
    from PIL import Image, ImageDraw
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    d.rectangle([x, y, x + w - 1, y + h - 1], fill=color)
    img.alpha_composite(ov)


def _alpha_circle(img, cx: int, cy: int, rad: int, color: RGBA) -> None:
    if color[3] <= 0 or rad <= 0:
        return
    from PIL import Image, ImageDraw
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=color)
    img.alpha_composite(ov)


def _paint_sprite(
    img,
    cells: Cells,
    *,
    cx: float = 75.0,
    foot_y: float = 107.0,
    shadow: bool = True,
    shadow_y: Optional[float] = None,
    shadow_alpha: float = 0.28,
    alpha: float = 1.0,
) -> None:
    from PIL import Image, ImageDraw
    ox = cx - 16.0 * U
    oy = foot_y - 32.0 * U
    sy = foot_y if shadow_y is None else shadow_y

    if shadow:
        ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)
        sa = max(0, min(255, round(255 * shadow_alpha * alpha)))
        d.rectangle([round(ox + 9 * U), round(sy), round(ox + 23 * U) - 1, round(sy) + 1], fill=(8, 10, 20, sa))
        d.rectangle([round(ox + 11 * U), round(sy + 2), round(ox + 21 * U) - 1, round(sy + 2)], fill=(8, 10, 20, sa))
        img.alpha_composite(ov)

    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    a255 = max(0, min(255, round(255 * alpha)))
    for (col, row), (r, g, b) in cells.items():
        px = round(ox + col * U)
        py = round(oy + row * U)
        d.rectangle([px, py, px + U - 1, py + U - 1], fill=(r, g, b, a255))
    img.alpha_composite(ov)


# ---------------------------------------------------------------------------
# Orbiting Science Particles: Molecules, Bubbling Beakers, Mini Sparks
# ---------------------------------------------------------------------------

def _orbit_point(ax: float, ay: float, rx: float, ry: float, tilt_deg: float, theta: float) -> Tuple[float, float, float]:
    lx = rx * math.cos(theta)
    ly = ry * math.sin(theta)
    ez = math.sin(theta)
    tilt = math.radians(tilt_deg)
    ct, st = math.cos(tilt), math.sin(tilt)
    return ax + lx * ct - ly * st, ay + lx * st + ly * ct, ez


def _size_from_ez(ez: float) -> int:
    if ez < -0.25:
        return 0
    if ez < 0.15:
        return 1
    if ez < 0.55:
        return 2
    return 3


def _draw_molecule(img, x: float, y: float, sidx: int, color: RGB, alpha: float = 1.0, glow: bool = False) -> None:
    """Draw a tiny floating pixel molecule (2- or 3-atom bonded cluster)."""
    if alpha <= 0.03:
        return
    from PIL import Image, ImageDraw
    cx, cy = round(x), round(y)
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    if glow and sidx >= 2:
        ga = max(0, min(255, round(46 * alpha)))
        d.ellipse([cx - 5, cy - 5, cx + 5, cy + 5], fill=(color[0], color[1], color[2], ga))
    a = max(0, min(255, round(255 * alpha)))
    ba = max(0, min(255, round(220 * alpha)))
    bond_col = (PAL["BOND"][0], PAL["BOND"][1], PAL["BOND"][2], ba)
    main_col = (color[0], color[1], color[2], a)
    hi_col = (min(255, color[0] + 70), min(255, color[1] + 70), min(255, color[2] + 70), a)

    if sidx <= 0:
        d.rectangle([cx - 1, cy - 1, cx + 1, cy + 1], fill=main_col)
    elif sidx == 1:
        # Diatomic dumbbell
        d.rectangle([cx - 2, cy, cx + 2, cy], fill=bond_col)
        d.rectangle([cx - 3, cy - 1, cx - 2, cy], fill=main_col)
        d.rectangle([cx + 1, cy - 1, cx + 2, cy], fill=hi_col)
    elif sidx == 2:
        # Triatomic bent molecule (e.g. H2O-style)
        d.line([(cx - 3, cy + 2), (cx, cy - 2), (cx + 3, cy + 2)], fill=bond_col, width=1)
        d.rectangle([cx - 1, cy - 3, cx + 1, cy - 1], fill=main_col)
        d.rectangle([cx - 4, cy + 1, cx - 2, cy + 3], fill=hi_col)
        d.rectangle([cx + 2, cy + 1, cx + 4, cy + 3], fill=hi_col)
    else:
        # 3-atom ring / branched molecule with highlight
        d.line([(cx - 3, cy + 2), (cx, cy - 3), (cx + 3, cy + 2), (cx - 3, cy + 2)], fill=bond_col, width=1)
        d.rectangle([cx - 1, cy - 4, cx + 1, cy - 2], fill=main_col)
        d.rectangle([cx - 4, cy + 1, cx - 2, cy + 3], fill=hi_col)
        d.rectangle([cx + 2, cy + 1, cx + 4, cy + 3], fill=main_col)
        d.rectangle([cx, cy - 3, cx, cy - 3], fill=hi_col)
    img.alpha_composite(ov)


def _draw_mini_beaker(img, x: float, y: float, sidx: int, color: RGB, frame: int, alpha: float = 1.0) -> None:
    """Draw a tiny bubbling pixel Erlenmeyer beaker."""
    if alpha <= 0.03:
        return
    from PIL import Image, ImageDraw
    cx, cy = round(x), round(y)
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    a = max(0, min(255, round(255 * alpha)))
    gl = (PAL["GLASS"][0], PAL["GLASS"][1], PAL["GLASS"][2], max(0, min(255, round(230 * alpha))))
    liq = (color[0], color[1], color[2], a)
    hi = (min(255, color[0] + 80), min(255, color[1] + 80), min(255, color[2] + 80), a)

    if sidx <= 1:
        # Compact mini vial/beaker
        d.rectangle([cx - 1, cy - 3, cx + 1, cy - 2], fill=gl)
        d.rectangle([cx - 2, cy - 1, cx + 2, cy + 2], fill=gl)
        d.rectangle([cx - 1, cy, cx + 1, cy + 1], fill=liq)
    else:
        # 6x7 bubbling flask
        d.rectangle([cx - 1, cy - 4, cx + 1, cy - 4], fill=gl)  # rim
        d.rectangle([cx - 1, cy - 3, cx + 1, cy - 2], fill=gl)  # neck
        d.rectangle([cx - 2, cy - 1, cx + 2, cy], fill=gl)      # upper body
        d.rectangle([cx - 3, cy + 1, cx + 3, cy + 3], fill=gl)  # base
        d.rectangle([cx - 2, cy + 1, cx + 2, cy + 2], fill=liq) # glowing potion
        d.rectangle([cx - 1, cy, cx + 1, cy], fill=hi)          # meniscus
        # Rising bubble above rim
        by = cy - 5 - ((frame // 2) % 3)
        d.rectangle([cx + ((frame // 3) % 2) - 1, by, cx + ((frame // 3) % 2), by + 1], fill=hi)
    img.alpha_composite(ov)


def _draw_spark(img, x: float, y: float, sidx: int, color: RGB, alpha: float = 1.0) -> None:
    """Draw a mini electric lightning bolt / plasma spark."""
    if alpha <= 0.03:
        return
    from PIL import Image, ImageDraw
    cx, cy = round(x), round(y)
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    a = max(0, min(255, round(255 * alpha)))
    col = (color[0], color[1], color[2], a)
    hi = (255, 255, 220, a)
    if sidx <= 0:
        d.rectangle([cx - 1, cy - 1, cx + 1, cy + 1], fill=col)
    elif sidx == 1:
        # 4-pixel micro bolt
        d.rectangle([cx, cy - 2, cx + 1, cy - 1], fill=col)
        d.rectangle([cx - 1, cy - 1, cx + 1, cy], fill=hi)
        d.rectangle([cx - 1, cy + 1, cx, cy + 2], fill=col)
    else:
        # Crisp pixel zigzag lightning bolt
        d.rectangle([cx, cy - 4, cx + 2, cy - 3], fill=col)
        d.rectangle([cx - 1, cy - 2, cx + 1, cy - 1], fill=hi)
        d.rectangle([cx - 2, cy, cx + 2, cy], fill=hi)
        d.rectangle([cx, cy + 1, cx + 1, cy + 2], fill=col)
        d.rectangle([cx - 1, cy + 3, cx, cy + 4], fill=col)
    img.alpha_composite(ov)


def _draw_trail_sq(img, x: float, y: float, size_px: int, color: RGB, alpha: float = 1.0) -> None:
    if alpha <= 0.02 or size_px <= 0:
        return
    half = size_px // 2
    _alpha_rect(img, round(x) - half, round(y) - half, size_px, size_px, _rgba(color, alpha))


def _hover_orbits(
    phase: float,
    *,
    ax: float = 75.0,
    ay: float = 78.0,
    rev: Sequence[int] = IDLE_REV,
    rx_scale: float = 1.0,
    ry_scale: float = 1.0,
    max_size: int = 3,
    trail_steps: Sequence[Tuple[float, int]] = ((0.04, 2),),
) -> Tuple[List[Tuple[float, int, float, float, int]], List[Tuple[float, int, float, float, int]]]:
    blobs, trails = [], []
    for k, (_nm, _col, tilt, rx, ry, phi0, _wx) in enumerate(ELECTRONS):
        th = phi0 + rev[k] * 2.0 * math.pi * phase
        px, py, ez = _orbit_point(ax, ay, rx * rx_scale, ry * ry_scale, tilt, th)
        blobs.append((ez, k, px, py, min(max_size, _size_from_ez(ez))))
        for lag_u, sz in trail_steps:
            tlag = th - rev[k] * 2.0 * math.pi * lag_u
            tx, ty, tez = _orbit_point(ax, ay, rx * rx_scale, ry * ry_scale, tilt, tlag)
            trails.append((tez, k, tx, ty, sz))
    blobs.sort(key=lambda item: item[0])
    trails.sort(key=lambda item: item[0])
    return blobs, trails


def _render_orbit_layer(
    img,
    blobs: Sequence[Tuple[float, int, float, float, int]],
    trails: Sequence[Tuple[float, int, float, float, int]],
    *,
    front: bool,
    mode: str = "mix_calm",
    frame: int = 0,
    palette: Optional[Sequence[RGB]] = None,
    alpha: float = 1.0,
    glow: bool = False,
) -> None:
    """Render science particles in front or behind Atom.

    mode:
      - 'mix_calm': molecules + bubbling beaker (slot 0 & 3)
      - 'mix_spark': molecules + mini lightning sparks + bubbling beaker
      - 'sparks': mini lightning sparks
      - 'molecules': molecules only
    """
    pal = palette if palette is not None else [sp[1] for sp in ELECTRONS]
    for pz, k, px, py, sz in trails:
        if (pz >= 0.0) == front:
            _draw_trail_sq(img, px, py, sz, pal[k], alpha=alpha * 0.75)
    for pz, k, px, py, sidx in blobs:
        if (pz >= 0.0) != front:
            continue
        col = pal[k]
        if mode == "sparks":
            _draw_spark(img, px, py, sidx, col, alpha=alpha)
        elif mode == "molecules":
            _draw_molecule(img, px, py, sidx, col, alpha=alpha, glow=glow)
        elif mode == "mix_spark":
            if k in (0, 2, 4):
                _draw_spark(img, px, py, sidx, col, alpha=alpha)
            elif k == 1:
                _draw_mini_beaker(img, px, py, sidx, col, frame, alpha=alpha)
            else:
                _draw_molecule(img, px, py, sidx, col, alpha=alpha, glow=glow)
        else:  # mix_calm
            if k in (0, 3):
                _draw_mini_beaker(img, px, py, sidx, col, frame, alpha=alpha)
            else:
                _draw_molecule(img, px, py, sidx, col, alpha=alpha, glow=glow)


def _draw_pixel_glyph(img, rows: Sequence[str], x: float, y: float, px: int, rgb: RGB, alpha: float = 1.0) -> None:
    if alpha <= 0.02:
        return
    from PIL import Image, ImageDraw
    ix, iy = round(x), round(y)
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    c = _rgba(rgb, alpha)
    for ry, line in enumerate(rows):
        for rx, ch in enumerate(line):
            if ch != ".":
                d.rectangle([ix + rx * px, iy + ry * px, ix + (rx + 1) * px - 1, iy + (ry + 1) * px - 1], fill=c)
    img.alpha_composite(ov)


def _draw_large_flask(img, cx: int, cy: int, frame: int, alpha: float = 1.0) -> None:
    """Draw a large bubbling green Erlenmeyer flask prop for `working`."""
    if alpha <= 0.04:
        return
    flask = (
        "...gggg...",
        "....gg....",
        "....gg....",
        "...g..g...",
        "..g....g..",
        ".g.LLLL.g.",
        "g.LLLLLL.g",
        "g.LLHHLL.g",
        "g.LLLLLL.g",
        ".gggggggg.",
    )
    pal = {
        "g": PAL["GLASS"],
        "L": PAL["VIAL_G"],
        "H": PAL["VIAL_G_HI"],
    }
    from PIL import Image, ImageDraw
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    a = max(0, min(255, round(255 * alpha)))
    for ry, line in enumerate(flask):
        for rx, ch in enumerate(line):
            if ch in pal:
                r, g, b = pal[ch]
                px, py = cx + rx * 2, cy + ry * 2
                d.rectangle([px, py, px + 1, py + 1], fill=(r, g, b, a))
    # Rising toxic green bubbles out of the neck
    for bi in range(3):
        t = ((frame + bi * 5) % 15) / 15.0
        bx = cx + 8 + round(math.sin(t * 6.28 + bi) * 2.5)
        by = round(cy - 2 - t * 14.0)
        ba = max(0, min(255, round(255 * alpha * math.sin(t * math.pi))))
        d.rectangle([bx, by, bx + 2, by + 2], fill=(PAL["VIAL_G_HI"][0], PAL["VIAL_G_HI"][1], PAL["VIAL_G_HI"][2], ba))
    img.alpha_composite(ov)


# ---------------------------------------------------------------------------
# All 19 State Renderers
# ---------------------------------------------------------------------------

def _new_frame():
    from PIL import Image
    return Image.new("RGBA", (FW, FH), (0, 0, 0, 0))


def _render_seq(draw_fn: Callable[[object, int], None], n: int) -> List:
    frames = []
    for f in range(n):
        im = _new_frame()
        draw_fn(im, f)
        frames.append(im)
    return frames


def build_renderers() -> Dict[str, Callable[[], Tuple[List, Tuple[int, int], object]]]:
    """Return {state: () -> (frames, loop_range, duration_ms_or_list)} for all 19 states.

    Every normal state totals 2400 ms and `angry` totals 4800 ms (2x normal loop)
    so the 4800 ms preview GIF completes exact integer cycles with zero cutoff.
    """

    def render_idle():
        n = 30
        def draw(im, f: int) -> None:
            ph = f / n
            bob = round(math.sin(2.0 * math.pi * ph * 2.0) * 1.5)
            eyes = "blink" if f in (14, 15) else "open"
            vial_b = (f // 8) % 2
            blobs, trails = _hover_orbits(ph, ax=75.0, ay=77.0 + bob * 0.4)
            _render_orbit_layer(im, blobs, trails, front=False, mode="mix_calm", frame=f, glow=True)
            _paint_sprite(im, _build_mad_cells(eyes=eyes, vial_bubble=vial_b), cx=75, foot_y=107 + bob)
            _render_orbit_layer(im, blobs, trails, front=True, mode="mix_calm", frame=f, glow=True)
        return _render_seq(draw, n), (0, n - 1), 80

    def render_typing():
        n_in, n_loop, n_out = 6, 24, 10
        n = n_in + n_loop + n_out  # 40 * 60 = 2400 ms
        wy = 26.0
        def draw(im, f: int) -> None:
            mode, k = _phase_3(f, n_in, n_loop, n_out)
            w = 1.0 if mode == "loop" else k
            tap_phase = ((f - n_in) // 2) % 4 if mode == "loop" else 0
            bounce = 1 if (mode == "loop" and (f - n_in) % 4 in (1, 2)) else 0
            blink = mode == "loop" and f in (17, 18)

            ax, ay = 75.0 - 4.0 * w, 78.0 + 3.0 * w
            tw = 1.15 + k * 3.0 if mode == "loop" else 0.0
            blobs, trails = [], []
            for idx, (_nm, _col, tilt, rx, ry, phi0, wx) in enumerate(ELECTRONS):
                if mode == "in":
                    th = phi0 + IDLE_REV[idx] * 2.0 * math.pi * (0.15 * k)
                elif mode == "loop":
                    th = phi0
                else:
                    th = phi0 - IDLE_REV[idx] * 2.0 * math.pi * (0.15 * (1.0 - k))
                ox_o, oy_o, ez = _orbit_point(ax, ay, rx, ry, tilt, th)
                dx, dy = ox_o - ax, oy_o - ay
                dist = math.hypot(dx, dy) + 1e-6
                side_dir = -1.0 if wx < ax else +1.0
                lower_boost = _clamp((oy_o - (ay - 10.0)) / 25.0)
                push = (11.0 + 15.0 * lower_boost) * w * (1.0 - w)
                px = _lerp(ox_o, wx, w) + side_dir * push
                py = _lerp(oy_o, wy, w) + (dy / dist) * 6.0 * w * (1.0 - w)
                pz = _lerp(ez, 1.0, w)
                if mode == "loop":
                    wave = math.exp(-((idx - tw) ** 2) / 1.1)
                    sidx = 3 if wave > 0.65 else (2 if wave > 0.28 else 1)
                else:
                    sidx = _size_from_ez(ez)
                blobs.append((pz, idx, px, py, sidx))
                if w < 0.25:
                    tlag = th - IDLE_REV[idx] * 2.0 * math.pi * 0.04
                    tx, ty, tez = _orbit_point(ax, ay, rx, ry, tilt, tlag)
                    trails.append((tez, idx, tx, ty, 2))
            blobs.sort(key=lambda it: it[0])
            trails.sort(key=lambda it: it[0])

            _render_orbit_layer(im, blobs, trails, front=False, mode="mix_calm", frame=f)
            if w < 0.35:
                squat = 1 if w > 0.15 else 0
                _paint_sprite(im, _build_mad_cells(eyes="open", arm_l="droop", arm_r="droop", squash=squat),
                              cx=75.0 - 4.0 * w, foot_y=107.0 + 1.0 * squat)
            else:
                sit_ox, sit_oy = 41.0, 47.0
                lap_drop = (1.0 - _clamp((w - 0.35) / 0.65)) * 16.0
                _alpha_rect(im, round(sit_ox + 5 * U), 107, 13 * U, 2, (8, 10, 20, 72))
                _alpha_rect(im, round(sit_ox + 8 * U), 109, 8 * U, 1, (8, 10, 20, 72))
                land_squash = 1 if (mode == "in" and f in (2, 3)) else bounce
                sit_cells = _build_mad_sitting_cells(tap_phase=tap_phase, blink=blink, squash=land_squash)
                _paint_sprite(im, sit_cells, cx=sit_ox + 16.0 * U, foot_y=sit_oy + 32.0 * U, shadow=False)

                lap_a = _clamp((w - 0.25) / 0.55)
                if lap_a > 0.05:
                    lpal = {"D": (52, 54, 62), "d": (44, 46, 54), "M": (126, 130, 142), "L": (168, 174, 188), "G": PAL["VIAL_G_HI"]}
                    for r, line in enumerate(_SITTING_LAPTOP):
                        for c, ch in enumerate(line):
                            if ch in lpal:
                                _alpha_rect(im, round(sit_ox + 2.0 + c * U), round(sit_oy + lap_drop + r * U), U, U, _rgba(lpal[ch], lap_a))
                    kx = round(sit_ox + 2.0 + (13 + (tap_phase % 2) * 3) * U)
                    ky = round(sit_oy + lap_drop + 23 * U)
                    _alpha_rect(im, kx, ky, U * 2, U, _rgba(PAL["VIAL_G_HI"], 0.65 * lap_a))
            _render_orbit_layer(im, blobs, trails, front=True, mode="mix_calm", frame=f)
        return _render_seq(draw, n), (n_in, n_in + n_loop - 1), 60

    def render_thinking():
        n_in, n_loop, n_out = 5, 20, 5
        n = n_in + n_loop + n_out  # 30 * 80 = 2400 ms
        def draw(im, f: int) -> None:
            mode, k = _phase_3(f, n_in, n_loop, n_out)
            w = 1.0 if mode == "loop" else k
            if mode == "in":
                eye_mode, shimmer_u, bob = ("look_ur" if f >= 2 else "open"), None, 0.0
            elif mode == "loop":
                fl = f - n_in
                eye_mode = "look_ur" if fl < 9 else ("blink" if fl == 9 else ("look_ul" if fl < 18 else "look_ur"))
                shimmer_u, bob = k, math.sin(2.0 * math.pi * k * 2.0) * 1.8
            else:
                fo = f - (n_in + n_loop)
                eye_mode, shimmer_u, bob = ("look_ur" if fo < 2 else "open"), None, 0.0

            lift = 6.0 * w + bob
            leg_mode = "tuck" if w >= 0.65 else ("half" if w >= 0.25 else "stand")
            orb_ay = _lerp(77.0, 68.0, w) - bob * 0.5

            def eval_theta(idx: int, ff: float) -> float:
                phi0 = ELECTRONS[idx][5]
                sign = 1.0 if THINK_REV[idx] >= 0 else -1.0
                if ff < 0:
                    return phi0 + IDLE_REV[idx] * 2.0 * math.pi * (ff / 20.0)
                if ff < n_in:
                    u_in = ff / float(n_in)
                    return phi0 + sign * math.pi * (u_in * u_in)
                if ff < n_in + n_loop:
                    ul = (ff - n_in) / float(n_loop)
                    return phi0 + sign * math.pi + THINK_REV[idx] * 4.0 * math.pi * ul
                uo = (ff - (n_in + n_loop)) / float(n_out)
                return phi0 + sign * math.pi + THINK_REV[idx] * 4.0 * math.pi + sign * math.pi * (1.0 - (1.0 - uo) ** 2)

            blobs, trails = [], []
            for idx, (_nm, _col, tilt, rx0, ry0, _phi0, _wx) in enumerate(ELECTRONS):
                tlt = _lerp(tilt, THINK_TILTS[idx], w)
                rx = _lerp(rx0, rx0 + 6.0, w)
                ry = _lerp(ry0, ry0 + 2.0, w)
                px, py, ez = _orbit_point(75.0, orb_ay, rx, ry, tlt, eval_theta(idx, float(f)))
                sidx = 3 if (w > 0.5 and ez > 0.25) else _size_from_ez(ez)
                blobs.append((ez, idx, px, py, sidx))
                if w >= 0.35:
                    for step_idx, (lag_f, dsz) in enumerate(((0.32, 4), (0.64, 3), (0.96, 2))):
                        if w < 0.65 and step_idx > 0:
                            continue
                        tx, ty, tez = _orbit_point(75.0, orb_ay, rx, ry, tlt, eval_theta(idx, float(f) - lag_f))
                        trails.append((tez, idx, tx, ty, dsz))
                else:
                    tx, ty, tez = _orbit_point(75.0, orb_ay, rx, ry, tlt, eval_theta(idx, float(f) - 0.96))
                    trails.append((tez, idx, tx, ty, 2))
            blobs.sort(key=lambda it: it[0])
            trails.sort(key=lambda it: it[0])

            _render_orbit_layer(im, blobs, trails, front=False, mode="mix_spark", frame=f)
            cells = _build_mad_cells(
                eyes=eye_mode, leg_l=leg_mode, leg_r=leg_mode,
                include_legs=(leg_mode != "tuck"), shimmer_u=shimmer_u,
            )
            _paint_sprite(im, cells, cx=75.0, foot_y=107.0 - lift, shadow_y=107.0, shadow_alpha=_lerp(0.28, 0.14, w))

            # Faint chalk math glyphs drifting during ponder, then Eureka! pixel lightbulb mid-loop
            if mode == "loop":
                fl = f - n_in  # 0..19
                if 1 <= fl <= 10:
                    ga = math.sin(((fl - 1) / 9.0) * math.pi) * 0.72
                    plus_g = (".#.", "###", ".#.")
                    eq_g = ("###", "...", "###")
                    _draw_pixel_glyph(im, plus_g, 44, 52 - fl * 0.6, 2, (226, 238, 250), ga)
                    _draw_pixel_glyph(im, eq_g, 102, 54 - fl * 0.5, 2, PAL["VIAL_C_HI"], ga)
                if 9 <= fl <= 18:
                    bu = (fl - 9) / 9.0
                    ba = min(1.0, math.sin(bu * math.pi) * 1.6)
                    bx, by = 71, round(24 - lift * 0.3)
                    # Warm glow halo + pixel lightbulb above wild hair
                    _alpha_circle(im, bx + 4, by + 4, 9, _rgba(PAL["SPARK_YEL"], 0.24 * ba))
                    bulb = (
                        ".HHH.",
                        "HYYYH",
                        "HYYWH",
                        ".YYY.",
                        "..B..",
                        "..B..",
                    )
                    bpal = {"H": (255, 246, 178), "Y": PAL["SPARK_YEL"], "W": (255, 255, 244), "B": PAL["BRASS"]}
                    for ry, line in enumerate(bulb):
                        for rx, ch in enumerate(line):
                            if ch in bpal:
                                _alpha_rect(im, bx + rx * 2, by + ry * 2, 2, 2, _rgba(bpal[ch], ba))
                    # Radiating Eureka rays on peak frames
                    if 11 <= fl <= 16:
                        for rx, ry in ((bx - 4, by + 2), (bx + 12, by + 2), (bx - 2, by - 3), (bx + 10, by - 3), (bx + 4, by - 5)):
                            _alpha_rect(im, rx, ry, 2, 2, _rgba(PAL["SPARK_YEL"], ba))

            _render_orbit_layer(im, blobs, trails, front=True, mode="mix_spark", frame=f)
        return _render_seq(draw, n), (n_in, n_in + n_loop - 1), 80

    def render_working():
        n_in, n_loop, n_out = 4, 22, 4
        n = n_in + n_loop + n_out  # 30 * 80 = 2400 ms
        spark_pal = [PAL["VIAL_G"], PAL["SPARK_YEL"], PAL["VIAL_C"], PAL["SPARK_LIME"], PAL["SPARK_MINT"]]
        def draw(im, f: int) -> None:
            mode, k = _phase_3(f, n_in, n_loop, n_out)
            a = 1.0 if mode == "loop" else k
            ph = (f / 15.0) % 1.0 if mode == "loop" else 0.2 * k
            blobs, trails = _hover_orbits(ph, ax=74.0, ay=77.0, rx_scale=0.95)
            _render_orbit_layer(im, blobs, trails, front=False, mode="mix_spark", frame=f, palette=spark_pal)
            _paint_sprite(im, _build_mad_cells(arm_r="raise", eyes="look_r" if a > 0.3 else "open", vial_bubble=(f // 4) % 2), cx=71, foot_y=107)
            _draw_large_flask(im, 102, 62 + round(math.sin(f * 0.45) * 1.5), f, alpha=a)
            _render_orbit_layer(im, blobs, trails, front=True, mode="mix_spark", frame=f, palette=spark_pal)
        return _render_seq(draw, n), (n_in, n_in + n_loop - 1), 80

    def render_exploring():
        n_in, n_loop, n_out = 4, 22, 4
        n = n_in + n_loop + n_out  # 30 * 80 = 2400 ms
        def draw(im, f: int) -> None:
            mode, k = _phase_3(f, n_in, n_loop, n_out)
            a = 1.0 if mode == "loop" else k
            ph = k if mode == "loop" else 0.2 * k
            eyes = ("look_r" if (f - n_in) % 12 < 6 else "look_l") if mode == "loop" else "open"
            blobs, trails = _hover_orbits(ph, ax=72.0, ay=77.0, rx_scale=0.90)
            _render_orbit_layer(im, blobs, trails, front=False, mode="molecules", frame=f)
            _paint_sprite(im, _build_mad_cells(eyes=eyes, arm_r="raise" if a > 0.3 else "rest"), cx=67, foot_y=107)
            if a > 0.05:
                # Glowing rotating DNA double-helix specimen on the right
                hx_c, hy0 = 116.0, 56
                twist = 2.0 * math.pi * ((f - n_in) / 22.0) if mode == "loop" else 0.0
                for row in range(16):
                    ry = hy0 + row * 2
                    ang = twist + row * 0.45
                    dx = math.sin(ang) * 7.0
                    z = math.cos(ang)
                    x1, x2 = round(hx_c + dx), round(hx_c - dx)
                    if row % 2 == 0 and abs(x2 - x1) >= 3:
                        lo_x, hi_x = min(x1, x2), max(x1, x2)
                        _alpha_rect(im, lo_x + 1, ry, hi_x - lo_x - 1, 2, _rgba(PAL["SPARK_YEL"], 0.65 * a))
                    c1, c2 = (PAL["VIAL_G_HI"], PAL["VIAL_C"]) if z >= 0 else (PAL["VIAL_C"], PAL["VIAL_G"])
                    _alpha_rect(im, x1 - 1, ry, 3, 2, _rgba(c1, a))
                    _alpha_rect(im, x2 - 1, ry, 3, 2, _rgba(c2, a))

                # Brass magnifying glass held up inspecting the DNA helix
                my_bob = round(math.sin(twist * 2.0) * 2.0)
                mx, my = 96, 68 + my_bob
                mag = (
                    "..BBBB..",
                    ".BhhLLB.",
                    "BhLLLLLB",
                    "BLLLLLLB",
                    "BLLLLLdB",
                    ".BLLLdB.",
                    "..BBBB..",
                    ".S......",
                    "S.......",
                )
                mpal = {"B": PAL["BRASS"], "L": PAL["LENS"], "h": PAL["LENS_HI"], "d": PAL["LENS_DK"], "S": PAL["STRAP"]}
                for ry, line in enumerate(mag):
                    for rx, ch in enumerate(line):
                        if ch in mpal:
                            _alpha_rect(im, mx + rx * 2, my + ry * 2, 2, 2, _rgba(mpal[ch], a))
            _render_orbit_layer(im, blobs, trails, front=True, mode="molecules", frame=f)
        return _render_seq(draw, n), (n_in, n_in + n_loop - 1), 80

    def render_running():
        n_in, n_loop, n_out = 4, 22, 4
        n = n_in + n_loop + n_out  # 30 * 80 = 2400 ms
        term_pal = [PAL["VIAL_G"], PAL["SPARK_YEL"], PAL["VIAL_C"], PAL["SPARK_LIME"], PAL["SPARK_MINT"]]
        def draw(im, f: int) -> None:
            mode, k = _phase_3(f, n_in, n_loop, n_out)
            a = 1.0 if mode == "loop" else k
            ph = (2.0 * k) % 1.0 if mode == "loop" else 0.25 * k
            blobs, trails = _hover_orbits(ph, ax=72.0, ay=77.0, rx_scale=0.92)
            _render_orbit_layer(im, blobs, trails, front=False, mode="sparks", frame=f, palette=term_pal)
            _paint_sprite(im, _build_mad_cells(eyes="look_r" if a > 0.3 else "open", hair_mode="spiky" if (f % 5 == 0 and a > 0.5) else "normal"), cx=67, foot_y=107)
            if a > 0.05:
                # Brass-and-copper Tesla Coil on the right arcing sparks to Atom's hair
                tx, ty = 104, 56
                coil = (
                    "..HHHH..",
                    ".HBBBBH.",
                    ".BDDDDD.",
                    "..oooo..",
                    "...SS...",
                    "..BBBB..",
                    "...SS...",
                    "..BBBB..",
                    "...SS...",
                    "..BBBB..",
                    "..DDDD..",
                    ".oooooo.",
                    "oooooooo",
                )
                cpal = {
                    "H": PAL["BRASS_HI"], "B": PAL["BRASS"], "D": PAL["BRASS_DK"],
                    "o": PAL["BRASS_OUT"], "S": PAL["COAT_SH"],
                }
                for ry, line in enumerate(coil):
                    for rx, ch in enumerate(line):
                        if ch in cpal:
                            _alpha_rect(im, tx + rx * 2, ty + ry * 2, 2, 2, _rgba(cpal[ch], a))
                # Pulsing electric glow on Tesla torus dome & crackling arc toward hair
                pulse = 0.5 + 0.5 * math.sin(f * 1.4)
                _alpha_circle(im, tx + 8, ty + 3, 7, _rgba(PAL["SPARK_MINT"], 0.26 * a * pulse))
                if mode == "loop" and (f % 3 != 2):
                    # Jagged cyan/yellow arc leaping from dome (106, 58) toward Atom's right hair (90, 52)
                    arc_pts = ((105, 58), (101, 54 + (f % 2) * 2), (96, 56 - (f % 3)), (92, 52 + (f % 2)))
                    for i_p, (ax_p, ay_p) in enumerate(arc_pts):
                        acol = PAL["SPARK_YEL"] if (i_p + f) % 2 == 0 else PAL["SPARK_MINT"]
                        _alpha_rect(im, ax_p, ay_p, 3, 2, _rgba(acol, a))
                    _draw_spark(im, tx + 16, ty + 1, 1, PAL["SPARK_YEL"], alpha=a)
            _render_orbit_layer(im, blobs, trails, front=True, mode="sparks", frame=f, palette=term_pal)
        return _render_seq(draw, n), (n_in, n_in + n_loop - 1), 80

    def render_delegating():
        n_in, n_loop, n_out = 4, 22, 4
        n = n_in + n_loop + n_out  # 30 * 80 = 2400 ms
        def _mini_scientist(im, mx: float, my: float, a: float) -> None:
            if a <= 0.05:
                return
            ix, iy = round(mx), round(my)
            _alpha_rect(im, ix - 5, iy - 4, 10, 8, _rgba(BODY_OUTLINE, a))
            _alpha_rect(im, ix - 4, iy - 2, 8, 5, _rgba(BODY_BRIGHT, a))
            _alpha_rect(im, ix - 6, iy - 6, 3, 3, _rgba(PAL["HAIR"], a))
            _alpha_rect(im, ix + 3, iy - 6, 3, 3, _rgba(PAL["HAIR"], a))
            _alpha_rect(im, ix - 3, iy - 7, 6, 2, _rgba(PAL["HAIR_HI"], a))
            _alpha_rect(im, ix - 4, iy - 4, 3, 2, _rgba(PAL["BRASS"], a))
            _alpha_rect(im, ix + 1, iy - 4, 3, 2, _rgba(PAL["BRASS"], a))
            _alpha_rect(im, ix - 4, iy + 2, 8, 2, _rgba(PAL["COAT"], a))
            _alpha_rect(im, ix + 1, iy + 2, 2, 1, _rgba(PAL["VIAL_G"], a))
            _alpha_rect(im, ix - 3, iy - 1, 2, 2, _rgba(EYE_BLACK, a))
            _alpha_rect(im, ix + 1, iy - 1, 2, 2, _rgba(EYE_BLACK, a))

        def draw(im, f: int) -> None:
            mode, k = _phase_3(f, n_in, n_loop, n_out)
            w = 1.0 if mode == "loop" else k
            ph = k if mode == "loop" else 0.25 * k
            blobs, trails = _hover_orbits(ph, ax=75.0, ay=77.0)
            _render_orbit_layer(im, blobs, trails, front=False, mode="molecules", frame=f)
            _paint_sprite(im, _build_mad_cells(eyes="look_ur" if w > 0.3 else "open"), cx=75, foot_y=107)
            if w > 0.05:
                for idx, (ox_m, oy_m) in enumerate(((-33, -24), (0, -36), (+33, -24))):
                    bob = round(2.0 * math.sin(2.0 * math.pi * (ph + idx * 0.33)))
                    bx = round(_lerp(75.0, 75.0 + ox_m, w))
                    by = round(_lerp(60.0, 48.0 + oy_m + bob, w))
                    for step in (1, 2):
                        u_d = step / 3.0
                        lx = round(_lerp(75.0, bx, u_d))
                        ly = round(_lerp(56.0, by, u_d))
                        col = ELECTRONS[(idx * 2) % len(ELECTRONS)][1]
                        if (f + step) % 2 == 0 or w > 0.8:
                            _draw_trail_sq(im, lx, ly, 2, col, alpha=w * 0.88)
                    _mini_scientist(im, bx, by, w)
            _render_orbit_layer(im, blobs, trails, front=True, mode="molecules", frame=f)
        return _render_seq(draw, n), (n_in, n_in + n_loop - 1), 80

    def render_asking():
        n_in, n_loop, n_out = 4, 22, 4
        n = n_in + n_loop + n_out  # 30 * 80 = 2400 ms
        q_glyph = (".###.", "#...#", "...#.", "..#..", ".....", "..#..")
        def draw(im, f: int) -> None:
            mode, k = _phase_3(f, n_in, n_loop, n_out)
            a = 1.0 if mode == "loop" else k
            ph = k if mode == "loop" else 0.2 * k
            bob = round(1.5 * math.sin(2.0 * math.pi * ph))
            blobs, trails = _hover_orbits(ph, ax=75.0, ay=77.0)
            _render_orbit_layer(im, blobs, trails, front=False, mode="mix_calm", frame=f)
            _paint_sprite(im, _build_mad_cells(eyes="look_ur" if a > 0.3 else "open"), cx=75, foot_y=107)
            if a > 0.05:
                # Mini dark-slate chalkboard speech bubble with chalk-green ?
                bx, by, bw, bh = 104, 30 + bob, 20, 22
                _alpha_rect(im, bx - 1, by - 1, bw + 2, bh + 2, _rgba(PAL["STRAP"], a))
                _alpha_rect(im, bx, by, bw, bh, _rgba((46, 58, 56), a))
                _alpha_rect(im, bx + 2, by + bh + 1, 4, 2, _rgba(PAL["STRAP"], a))
                _draw_pixel_glyph(im, q_glyph, bx + 5, by + 4, 2, PAL["VIAL_G_HI"], a * (0.8 + 0.2 * math.sin(2.0 * math.pi * ph)))
                _alpha_rect(im, bx + 13, by + 18, 4, 2, _rgba((226, 238, 240), 0.7 * a))
            _render_orbit_layer(im, blobs, trails, front=True, mode="mix_calm", frame=f)
        return _render_seq(draw, n), (n_in, n_in + n_loop - 1), 80

    def render_listening():
        n = 30
        def draw(im, f: int) -> None:
            ph = f / n
            bob = round(math.sin(2.0 * math.pi * ph * 2.0) * 1.0)
            blobs, trails = _hover_orbits(ph, ax=75.0, ay=77.0 + bob * 0.3)
            _render_orbit_layer(im, blobs, trails, front=False, mode="molecules", frame=f, glow=True)
            _paint_sprite(im, _build_mad_cells(eyes="blink" if f in (12, 13) else "look_d"), cx=75, foot_y=107 + bob)
            for ring in range(2):
                prog = (ph * 2.0 + ring * 0.5) % 1.0
                dx = round(31 + prog * 10)
                a = math.sin(prog * math.pi) * 0.75
                col = ELECTRONS[ring][1]
                for side in (-1, 1):
                    _alpha_rect(im, 75 + side * dx, 72, 2, 10, _rgba(col, a))
                    _alpha_rect(im, 75 + side * (dx - 2), 69, 2, 3, _rgba(col, a))
                    _alpha_rect(im, 75 + side * (dx - 2), 82, 2, 3, _rgba(col, a))
            _render_orbit_layer(im, blobs, trails, front=True, mode="molecules", frame=f, glow=True)
        return _render_seq(draw, n), (0, n - 1), 80

    def render_watching():
        n = 30
        def draw(im, f: int) -> None:
            ph = f / n
            eyes = "look_l" if f < 10 else ("look_r" if f < 22 else "open")
            blobs, trails = _hover_orbits(ph, ax=75.0, ay=77.0)
            _render_orbit_layer(im, blobs, trails, front=False, mode="molecules", frame=f)
            _paint_sprite(im, _build_mad_cells(eyes=eyes), cx=75, foot_y=107)
            for j, ox_p in enumerate((-5, 0, 5)):
                h = 2 + (1 if ((f // 3 + j) % 2 == 0) else 0) * 2
                col = ELECTRONS[j][1]
                _alpha_rect(im, 75 + ox_p, 33 - h, 2, h, _rgba(col, 0.90))
            _render_orbit_layer(im, blobs, trails, front=True, mode="molecules", frame=f)
        return _render_seq(draw, n), (0, n - 1), 80

    def render_dance():
        n_in, n_loop, n_out = 5, 30, 5  # 40 frames, durations[0]=65, total=2400 ms
        n = n_in + n_loop + n_out
        def draw(im, f: int) -> None:
            mode, k = _phase_3(f, n_in, n_loop, n_out)
            amp = 1.0 if mode == "loop" else k
            beat = (f - n_in) / 7.5 if mode == "loop" else (f / 7.5)
            hop = (2.5 + abs(math.sin(beat * math.pi)) * 4.5) * amp
            sway_x = math.sin(beat * math.pi) * 2.0 * amp
            step_l = "kick_out" if (f % 10 < 5 and amp > 0.35) else "hop"
            step_r = "kick_out" if (f % 10 >= 5 and amp > 0.35) else "hop"
            wave_up = f % 8 < 4

            blobs, trails = _hover_orbits(f / 30.0, ax=75.0, ay=73.0 - hop * 0.4, ry_scale=1.15)
            _render_orbit_layer(im, blobs, trails, front=False, mode="mix_spark", frame=f)
            cells = _build_mad_cells(
                arm_l="wave" if wave_up else "raise",
                arm_r="raise" if wave_up else "wave",
                leg_l=step_l,
                leg_r=step_r,
                eyes="happy" if amp > 0.2 else "open",
                vial_bubble=(f // 3) % 2,
            )
            _paint_sprite(im, cells, cx=75.0 + sway_x, foot_y=107.0 - hop, shadow_y=107.0, shadow_alpha=max(0.14, 0.28 - hop * 0.02))
            if amp > 0.15:
                # All floating dance accents bounce & groove along with Atom's beat!
                sx = 41.0 - math.sin(beat * math.pi) * 3.0 * amp
                sy = 44.0 - abs(math.sin(beat * math.pi)) * 5.0 * amp
                bx = 108.0 + math.sin(beat * math.pi) * 3.5 * amp
                by = 46.0 - abs(math.cos(beat * math.pi)) * 5.5 * amp
                mx = 43.0 + math.cos(beat * math.pi) * 2.5 * amp
                my = 64.0 - abs(math.cos(beat * math.pi)) * 4.0 * amp
                _draw_spark(im, sx, sy, 2, PAL["SPARK_YEL"], alpha=amp * (0.65 + 0.35 * math.sin(f * 0.7)))
                _draw_mini_beaker(im, bx, by, 2, PAL["VIAL_G"], f, alpha=amp)
                _draw_molecule(im, mx, my, 2, PAL["VIAL_C"], alpha=amp * 0.95)
            _render_orbit_layer(im, blobs, trails, front=True, mode="mix_spark", frame=f)
        durs = [65] + [60] * 38 + [55]  # sum = 2400 ms, tests require durations[0]==65 & len==40
        return _render_seq(draw, n), (n_in, n_in + n_loop - 1), durs

    def render_done():
        n = 30  # 30 * 80 = 2400 ms
        def draw(im, f: int) -> None:
            ph = f / n
            hop = abs(math.sin(2.0 * math.pi * ph * 2.0)) * 4.5
            blobs, trails = _hover_orbits(ph, ax=75.0, ay=74.0 - hop * 0.4)
            _render_orbit_layer(im, blobs, trails, front=False, mode="mix_calm", frame=f)
            cells = _build_mad_cells(arm_l="wave", arm_r="wave", leg_l="hop", leg_r="hop", eyes="happy", shimmer_u=ph, vial_bubble=(f // 4) % 2)
            _paint_sprite(im, cells, cx=75, foot_y=107 - hop, shadow_y=107, shadow_alpha=max(0.14, 0.28 - hop * 0.02))
            # Triumphant glowing golden-green elixir raised aloft on right side
            ex, ey = 104, round(49 - hop)
            _alpha_circle(im, ex + 5, ey + 7, 10, _rgba(PAL["VIAL_G_HI"], 0.22 + 0.12 * math.sin(ph * 6.28 * 2)))
            elixir = (
                ".gggg.",
                "..gg..",
                ".gYYg.",
                "gYLLHg",
                "gLLLLg",
                ".gggg.",
            )
            epal = {"g": PAL["GLASS"], "L": PAL["VIAL_G"], "H": PAL["VIAL_G_HI"], "Y": PAL["SPARK_YEL"]}
            for ry, line in enumerate(elixir):
                for rx, ch in enumerate(line):
                    if ch in epal:
                        _alpha_rect(im, ex + rx * 2, ey + ry * 2, 2, 2, _rgba(epal[ch], 1.0))
            # Crisp 4-point celebration star flares & rising sparkle motes
            for sx, sy, col in ((40, round(46 - hop), PAL["SPARK_YEL"]), (116, round(42 - hop), PAL["VIAL_G_HI"])):
                _alpha_rect(im, sx - 2, sy, 6, 2, _rgba(col, 0.9))
                _alpha_rect(im, sx, sy - 2, 2, 6, _rgba(col, 0.9))
            for idx in range(5):
                t = (ph + idx * 0.2) % 1.0
                sx = 44 + idx * 15 + math.sin(t * 6.28 + idx) * 3.5
                sy = 28 + t * 38.0
                _draw_trail_sq(im, sx, sy, 2, ELECTRONS[idx][1], alpha=math.sin(t * math.pi) * 0.9)
            _render_orbit_layer(im, blobs, trails, front=True, mode="mix_calm", frame=f)
        return _render_seq(draw, n), (0, n - 1), 80

    def render_happy():
        n = 30  # 30 * 80 = 2400 ms
        heart = (".#.#.", "#####", "#####", ".###.", "..#..")
        def draw(im, f: int) -> None:
            ph = f / n
            hop = abs(math.sin(2.0 * math.pi * ph * 2.0)) * 4.0
            wave = f % 10 < 5
            blobs, trails = _hover_orbits(ph, ax=75.0, ay=75.0 - hop * 0.4)
            _render_orbit_layer(im, blobs, trails, front=False, mode="mix_calm", frame=f)
            cells = _build_mad_cells(
                arm_l="wave" if wave else "raise",
                arm_r="raise" if wave else "wave",
                eyes="happy",
                mood_tint="happy",
                mood_amt=0.9,
                squash=1 if hop < 0.8 else 0,
                shimmer_u=ph,
                vial_bubble=(f // 4) % 2,
            )
            _paint_sprite(im, cells, cx=75, foot_y=107 - hop, shadow_y=107)
            for hx, off in ((42, 0.0), (100, 0.5)):
                t = (ph + off) % 1.0
                hy = 60 - t * 26.0
                _draw_pixel_glyph(im, heart, hx, hy, 2, (255, 134, 178), math.sin(t * math.pi))
            _render_orbit_layer(im, blobs, trails, front=True, mode="mix_calm", frame=f)
        return _render_seq(draw, n), (0, n - 1), 80

    def render_angry():
        """2x-length loop (4800 ms): POOF cloud explosion (vanishes) -> spiral atom reconstruction -> flash -> body back."""
        n_in, n_loop, n_out = 6, 30, 6
        n = n_in + n_loop + n_out  # 42 frames (tests require len==42, loop==[6, 35])
        angry_pal = [(255, 138, 64), PAL["SPARK_YEL"], (255, 96, 68), (255, 186, 76), (255, 118, 64)]

        # Cartoon smoke-cloud puff offsets (dx, dy, radius, color)
        cloud_puffs = (
            (0, -4, 15, (246, 242, 232)),
            (-14, -2, 12, (232, 226, 218)),
            (14, -2, 12, (232, 226, 218)),
            (-9, -14, 11, (248, 245, 238)),
            (10, -13, 11, (244, 240, 232)),
            (-10, 9, 11, (214, 208, 206)),
            (11, 9, 11, (214, 208, 206)),
            (0, 11, 10, (186, 180, 186)),
        )

        # Deterministic spiral-arm atoms for second-half reconstruction (colored from Atom's palette)
        spiral_colors = (
            BODY_BRIGHT, BODY_BRIGHT, BODY_MID,
            PAL["COAT"], PAL["HAIR_HI"],
            PAL["BRASS"], PAL["VIAL_G"], PAL["VIAL_C"],
            PAL["SPARK_YEL"],
        )
        spiral_atoms: List[Tuple[int, float, float, RGB]] = []
        for idx in range(72):
            arm = idx % 6
            ring_u = (idx // 6) / 11.0  # 0..1 staggered along spiral
            base_ang = arm * (2.0 * math.pi / 6.0) + ring_u * 1.4
            r_max = 46.0 + (idx % 4) * 5.0
            spiral_atoms.append((idx, base_ang, r_max * (0.45 + 0.55 * ring_u), spiral_colors[idx % len(spiral_colors)]))

        def _draw_poof_cloud(im, cx: float, cy: float, expand: float, fade: float, warm_glow: float = 0.0) -> None:
            if fade <= 0.03:
                return
            for pdx, pdy, prad, pcol in cloud_puffs:
                px = round(cx + pdx * (0.55 + 0.85 * expand))
                py = round(cy + pdy * (0.55 + 0.85 * expand) - expand * 6.0)
                rr = max(2, round(prad * (0.65 + 0.55 * expand)))
                _alpha_circle(im, px, py, rr, _rgba(pcol, fade))
            if warm_glow > 0.05:
                _alpha_circle(im, round(cx), round(cy), round(12 + 8 * expand), _rgba((255, 198, 92), warm_glow * fade))

        def draw(im, f: int) -> None:
            mode, k = _phase_3(f, n_in, n_loop, n_out)
            if mode != "loop":
                amp = k
                shake = math.sin(f * 2.2) * 1.6 * amp
                cx = 75.0 + shake
                for rad, ast in ((40, 0.04), (32, 0.08), (24, 0.13)):
                    _alpha_circle(im, round(cx), 79, rad, _rgba((245, 112, 56), ast * amp))
                cells = _build_mad_cells(
                    arm_l="tense" if amp > 0.25 else "rest",
                    arm_r="tense" if amp > 0.25 else "rest",
                    hair_mode="spiky" if amp > 0.25 else "normal",
                    eyes="angry" if amp > 0.2 else "open",
                    squash=1 if amp > 0.5 and (f % 2 == 1) else 0,
                )
                _paint_sprite(im, cells, cx=cx, foot_y=107)
                blobs, trails = _hover_orbits(f / 14.0, ax=cx, ay=74.0, rx_scale=1.02)
                _render_orbit_layer(im, blobs, trails, front=True, mode="sparks", frame=f, palette=angry_pal, alpha=amp)
                return

            fl = f - n_in  # 0..29
            if fl <= 2:
                # 1. Boiling pressure build-up with steam puffs shooting out
                shake = math.sin(fl * 3.1) * 2.5
                cx = 75.0 + shake
                _alpha_circle(im, round(cx), 76, 34 + fl * 4, _rgba((255, 112, 48), 0.18 + fl * 0.07))
                _paint_sprite(im, _build_mad_cells(arm_l="tense", arm_r="tense", hair_mode="spiky", eyes="angry", squash=1), cx=cx, foot_y=107)
                # Little side steam puffs
                for side in (-1, 1):
                    _alpha_circle(im, round(cx + side * (26 + fl * 4)), 62 - fl * 3, 4 + fl, _rgba((246, 242, 234), 0.78))
                blobs, trails = _hover_orbits(fl / 8.0, ax=cx, ay=74.0, rx_scale=1.05)
                _render_orbit_layer(im, blobs, trails, front=True, mode="sparks", frame=f, palette=angry_pal)
                return

            if fl <= 13:
                # 2. First half: POOF! Cartoon cloud explosion -> Atom vanishes completely!
                u = (fl - 3) / 10.0  # 0.0 .. 1.0
                if fl <= 4:
                    # Bright comic blast flash & shockwave right as he vanishes
                    flash_a = 1.0 if fl == 3 else 0.55
                    _alpha_circle(im, 75, 76, 28 + (fl - 3) * 10, _rgba(PAL["SPARK_YEL"], 0.45 * flash_a))
                    _alpha_circle(im, 75, 76, 16, _rgba((255, 255, 240), 0.85 * flash_a))
                # Expanding & dissipating cartoon smoke cloud (keeps subtle wisp at u=1.0 so no blank frame)
                cloud_fade = 0.96 if u < 0.35 else max(0.18, 1.0 - (u - 0.35) / 0.72)
                _draw_poof_cloud(im, 75.0, 76.0, expand=u * 1.15, fade=cloud_fade, warm_glow=max(0.0, 0.7 - u * 1.6))

                # Brass goggles & sparks fly out of the POOF cloud in fl=3..9
                if fl <= 9:
                    gu = (fl - 3) / 6.0
                    gx = round(75 - 18 - gu * 18)
                    gy = round(62 - math.sin(gu * math.pi) * 18 - gu * 6)
                    ga = max(0.0, 1.0 - max(0.0, (gu - 0.5) * 2.0))
                    _alpha_rect(im, gx, gy, 10, 5, _rgba(PAL["BRASS"], ga))
                    _alpha_rect(im, gx + 2, gy + 1, 3, 3, _rgba(PAL["LENS"], ga))
                    _alpha_rect(im, gx + 6, gy + 1, 3, 3, _rgba(PAL["LENS"], ga))
                # Outward blast sparks
                if fl <= 10:
                    su = (fl - 3) / 7.0
                    for si in range(6):
                        ang = si * (math.pi / 3.0) + 0.3
                        sx = 75.0 + math.cos(ang) * (16.0 + su * 36.0)
                        sy = 76.0 + math.sin(ang) * (14.0 + su * 30.0)
                        _draw_spark(im, sx, sy, 1 if su < 0.5 else 0, angry_pal[si % len(angry_pal)], alpha=1.0 - su)
                return

            if fl == 14:
                # Brief pause after vanishing: faint drifting smoke wisp + tiny outer spark glints
                _draw_poof_cloud(im, 75.0, 70.0, expand=1.25, fade=0.14)
                for si in range(4):
                    ang = si * (math.pi / 2.0) + 0.4
                    _draw_trail_sq(im, 75 + math.cos(ang) * 44, 76 + math.sin(ang) * 34, 2, PAL["SPARK_MINT"], alpha=0.55)
                return

            if fl <= 23:
                # 3. Second half (fl=15..23): Atoms SPIRAL into the center!
                u_sp = (fl - 14) / 9.0  # 0.11 .. 1.0
                ease = _smoothstep(u_sp)
                rad_scale = 1.0 - ease
                twist = ease * 3.2 * math.pi  # ~1.6 turns spiraling inward
                from PIL import Image, ImageDraw
                ov = Image.new("RGBA", im.size, (0, 0, 0, 0))
                d = ImageDraw.Draw(ov)
                # Subtle floor shadow growing as atoms gather
                _alpha_rect(im, 64, 107, 22, 2, _rgba((8, 10, 20), 0.22 * ease))
                # Faint center pull glow
                _alpha_circle(im, 75, 76, round(6 + 10 * ease), _rgba(PAL["SPARK_MINT"], 0.14 + 0.22 * ease))

                for _idx, base_ang, r_max, rgb in spiral_atoms:
                    r_now = r_max * rad_scale
                    th = base_ang + twist
                    px = round(75.0 + math.cos(th) * r_now)
                    py = round(76.0 + math.sin(th) * r_now * 0.84)
                    # 2-step trailing spiral dot
                    for lag, ta in ((0.35, 110), (0.68, 55)):
                        r_t = r_max * min(1.0, rad_scale + lag * 0.14)
                        th_t = th - lag * 0.45
                        tx = round(75.0 + math.cos(th_t) * r_t)
                        ty = round(76.0 + math.sin(th_t) * r_t * 0.84)
                        if 2 <= tx < FW - 3 and 2 <= ty < FH - 3:
                            d.rectangle([tx, ty, tx + 1, ty + 1], fill=(rgb[0], rgb[1], rgb[2], ta))
                    if 2 <= px < FW - 3 and 2 <= py < FH - 3:
                        sz = 2 if r_now > 12 else 3
                        d.rectangle([px, py, px + sz - 1, py + sz - 1], fill=(rgb[0], rgb[1], rgb[2], 255))
                im.alpha_composite(ov)
                return

            if fl in (24, 25):
                # 4. Small crisp recombination FLASH -> body reappears!
                if fl == 24:
                    _alpha_circle(im, 75, 76, 26, _rgba(PAL["SPARK_MINT"], 0.48))
                    _alpha_circle(im, 75, 76, 16, _rgba((255, 255, 240), 0.90))
                    # Crisp 4-point star flare
                    _alpha_rect(im, 53, 75, 44, 2, _rgba((255, 255, 235), 0.88))
                    _alpha_rect(im, 74, 54, 2, 44, _rgba((255, 255, 235), 0.88))
                else:
                    _paint_sprite(im, _build_mad_cells(arm_l="tense", arm_r="tense", hair_mode="spiky", eyes="angry", squash=1), cx=75.0, foot_y=107.0)
                    _alpha_circle(im, 75, 76, 24, _rgba(PAL["SPARK_MINT"], 0.34))
                    _alpha_circle(im, 75, 76, 12, _rgba((255, 255, 240), 0.50))
                return

            # 5. Body is back (fl=26..29), bouncy settle & fierce angry glare!
            sq = 1 if fl == 26 else 0
            _paint_sprite(im, _build_mad_cells(arm_l="tense", arm_r="tense", hair_mode="spiky", eyes="angry", squash=sq), cx=75.0, foot_y=107.0)
            blobs, trails = _hover_orbits(fl / 14.0, ax=75.0, ay=74.0, rx_scale=1.0)
            _render_orbit_layer(im, blobs, trails, front=True, mode="sparks", frame=f, palette=angry_pal)

        durs = [80] * 6 + [128] * 30 + [80] * 6  # sum = 4800 ms (exact 2x normal 2400 ms loop!)
        return _render_seq(draw, n), (n_in, n_in + n_loop - 1), durs

    def render_sad():
        n_in, n_loop, n_out = 6, 30, 6  # 42 frames (tests require len==42, loop==[6, 35])
        n = n_in + n_loop + n_out
        def draw(im, f: int) -> None:
            mode, k = _phase_3(f, n_in, n_loop, n_out)
            amp = 1.0 if mode == "loop" else k
            blobs, trails = _hover_orbits(f / 60.0, ax=75.0, ay=80.0, rx_scale=0.88, max_size=2)
            _render_orbit_layer(im, blobs, trails, front=False, mode="molecules", frame=f, alpha=0.55)
            cells = _build_mad_cells(
                arm_l="droop" if amp > 0.2 else "rest",
                arm_r="droop" if amp > 0.2 else "rest",
                hair_mode="droop" if amp > 0.2 else "normal",
                eyes="sad" if amp > 0.2 else "open",
                mood_tint="sad" if amp > 0.1 else None,
                mood_amt=amp,
                squash=1 if amp > 0.4 else 0,
            )
            _paint_sprite(im, cells, cx=75, foot_y=107)
            if amp > 0.25:
                for idx, tx in enumerate((64, 86)):
                    t = ((f - n_in + idx * 14) % 24) / 24.0
                    _alpha_rect(im, tx, round(82 + t * 20.0), 2, 4, _rgba((122, 220, 255), math.sin(t * math.pi) * amp))
            _render_orbit_layer(im, blobs, trails, front=True, mode="molecules", frame=f, alpha=0.55)
        durs = [60] * 12 + [56] * 30  # sum = 2400 ms
        return _render_seq(draw, n), (n_in, n_in + n_loop - 1), durs

    def render_error():
        """2x-length loop (4800 ms): adds magenta drop to green beaker -> blows up in face -> half-black soot face."""
        n = 48  # 48 * 100 ms = 4800 ms (exact 2x normal 2400 ms loop!)
        reagent_col: RGB = (232, 74, 240)
        reagent_hi: RGB = (255, 168, 255)
        boom_pal = [(255, 110, 64), PAL["SPARK_YEL"], (255, 86, 108), (255, 206, 92), (255, 132, 72)]

        def _draw_lab_beaker(im, bx: int, by: int, liq_col: RGB, liq_hi: RGB, bubble_f: int, cracked: bool = False) -> None:
            flask = (
                "...gggg..." if not cracked else "..........",
                "....gg...." if not cracked else "..........",
                "....gg...." if not cracked else "...g..g...",
                "...g..g..." if not cracked else "...g..g...",
                "..g....g.." if not cracked else "..g....g..",
                ".g.LLLL.g." if not cracked else ".g......g.",
                "g.LLLLLL.g" if not cracked else "g........g",
                "g.LLHHLL.g" if not cracked else "g........g",
                "g.LLLLLL.g" if not cracked else "g.gg..gg.g",
                ".gggggggg." if not cracked else ".gggggggg.",
            )
            fpal = {"g": PAL["GLASS"], "L": liq_col, "H": liq_hi}
            for ry, line in enumerate(flask):
                for rx, ch in enumerate(line):
                    if ch in fpal:
                        _alpha_rect(im, bx + rx * 2, by + ry * 2, 2, 2, _rgba(fpal[ch], 1.0))
            if not cracked:
                for bi in range(2):
                    t = ((bubble_f + bi * 5) % 10) / 10.0
                    px = bx + 8 + round(math.sin(t * 6.28 + bi) * 2.0)
                    py = round(by - 2 - t * 10.0)
                    _alpha_rect(im, px, py, 2, 2, _rgba(liq_hi, math.sin(t * math.pi)))

        def draw(im, f: int) -> None:
            if f <= 13:
                # 1. Adding magenta reagent drop to green beaker on the right (f=0..13)
                cx = 68.0
                _paint_sprite(im, _build_mad_cells(arm_r="raise", eyes="look_r"), cx=cx, foot_y=107)
                # Tiny dropper/pipette held near raised right hand above beaker
                dx_drop, dy_drop = 107, 46 + (1 if f in (5, 6, 7) else 0)
                _alpha_rect(im, dx_drop, dy_drop, 4, 8, _rgba(PAL["GLASS"], 0.95))
                _alpha_rect(im, dx_drop + 1, dy_drop + 3, 2, 4, _rgba(reagent_col, 1.0))
                _alpha_rect(im, dx_drop + 1, dy_drop + 8, 2, 3, _rgba(PAL["GLASS"], 0.95))
                # Falling drop (f=6..10)
                if 6 <= f <= 10:
                    du = (f - 6) / 4.0
                    _alpha_rect(im, dx_drop + 1, round(dy_drop + 11 + du * 18), 2, 3, _rgba(reagent_hi, 1.0))

                # Beaker shifts from toxic green -> volatile unstable orange-yellow after drop lands
                if f <= 10:
                    liq_c, liq_h = PAL["VIAL_G"], PAL["VIAL_G_HI"]
                else:
                    liq_c, liq_h = ((255, 118, 48), PAL["SPARK_YEL"]) if f % 2 == 1 else (reagent_col, (255, 232, 128))
                by_jiggle = 68 + (round(math.sin(f * 2.8) * 1.5) if f >= 11 else 0)
                _draw_lab_beaker(im, 100, by_jiggle, liq_c, liq_h, f)
                return

            if f <= 20:
                # 2. BOOM! Beaker blows up straight into his face (f=14..20)!
                shake = math.sin(f * 2.4) * 2.0
                soot_on = f >= 17
                _paint_sprite(
                    im,
                    _build_mad_cells(arm_l="tense", arm_r="tense", hair_mode="spiky", eyes="soot_shock" if soot_on else "wide", soot_right=soot_on),
                    cx=70.0 + shake,
                    foot_y=107,
                )
                if f <= 16:
                    # Blinding orange/yellow explosion centered at beaker & right cheek
                    u_b = (f - 14) / 2.0
                    _alpha_circle(im, 90, 72, round(18 + u_b * 18), _rgba((255, 134, 48), 0.72))
                    _alpha_circle(im, 88, 72, round(10 + u_b * 10), _rgba(PAL["SPARK_YEL"], 0.92))
                    _alpha_circle(im, 86, 72, 7, _rgba((255, 255, 236), 0.95))
                    for si in range(5):
                        ang = si * 1.2 + f * 0.4
                        _draw_spark(im, 88 + math.cos(ang) * (14 + u_b * 14), 72 + math.sin(ang) * (12 + u_b * 12), 2, boom_pal[si], alpha=1.0)
                else:
                    # Billowy dark/gray cartoon smoke puff clearing off his face
                    u_s = (f - 17) / 3.0
                    fade = 0.90 * (1.0 - u_s * 0.65)
                    for pdx, pdy, pr, pcol in ((0, 0, 14, (132, 126, 136)), (-10, -8, 10, (176, 170, 178)), (10, -6, 11, (96, 92, 102)), (4, 8, 9, (156, 150, 158))):
                        _alpha_circle(im, round(86 + pdx * (0.7 + u_s * 0.6)), round(70 + pdy - u_s * 10), round(pr * (0.85 + u_s * 0.3)), _rgba(pcol, fade))
                return

            # 3. Half-black soot aftermath: stunned, blinking white eye on soot half, smoke wisps rising (f=21..47)
            blink = f in (26, 27, 37, 38)
            shake_off = math.sin((f - 44) * 2.8) * 1.8 if f >= 45 else 0.0
            sq = 1 if (f in (21, 22) or f >= 45) else 0
            cells = _build_mad_cells(
                arm_l="droop",
                arm_r="droop",
                hair_mode="spiky",
                eyes="soot_shock",
                squash=sq,
                soot_right=(f < 47),
                soot_blink=blink,
            )
            _paint_sprite(im, cells, cx=70.0 + shake_off, foot_y=107)

            # Cracked empty smoking beaker stub on the right
            _draw_lab_beaker(im, 102, 74, PAL["VIAL_G"], PAL["VIAL_G_HI"], f, cracked=True)

            # Lazy curling gray smoke wisps drifting up from singed right hair & cracked beaker
            for w_idx, (wx0, wy0, spd) in enumerate(((84, 42, 18.0), (92, 48, 14.0), (110, 70, 16.0))):
                wt = ((f - 21 + w_idx * 7) % 20) / 20.0
                wx = round(wx0 + math.sin(wt * 6.28 + w_idx) * 3.0)
                wy = round(wy0 - wt * spd)
                wa = math.sin(wt * math.pi) * 0.62 * (1.0 if f < 45 else 0.4)
                _alpha_circle(im, wx, wy, 3 if wt < 0.6 else 4, _rgba((168, 164, 174), wa))

            # Subtle shocked sparks on soot aftermath
            if f < 44:
                blobs, trails = _hover_orbits((f - 21) / 24.0, ax=70.0, ay=78.0, rx_scale=0.92, max_size=2)
                _render_orbit_layer(im, blobs, trails, front=True, mode="sparks", frame=f, palette=boom_pal, alpha=0.55)

        return _render_seq(draw, n), (21, 47), 100

    def render_canceled():
        n = 30
        def draw(im, f: int) -> None:
            ph = f / n
            recoil = abs(math.sin(2.0 * math.pi * ph * 2.0)) * 2.0
            blobs, trails = _hover_orbits(ph, ax=75.0, ay=78.0, rx_scale=0.92, max_size=2)
            _render_orbit_layer(im, blobs, trails, front=False, mode="molecules", frame=f, alpha=0.72)
            cells = _build_mad_cells(arm_l="raise", arm_r="raise", eyes="wide", mood_tint="canceled", mood_amt=1.0)
            _paint_sprite(im, cells, cx=75, foot_y=107 - recoil, shadow_y=107)
            _render_orbit_layer(im, blobs, trails, front=True, mode="molecules", frame=f, alpha=0.72)
        return _render_seq(draw, n), (0, n - 1), 80

    def render_tired():
        n = 30
        def draw(im, f: int) -> None:
            ph = f / n
            sq = 1 if math.sin(2.0 * math.pi * ph) > 0.0 else 0
            blobs, trails = _hover_orbits(ph * 0.5, ax=75.0, ay=80.0, rx_scale=0.86, max_size=1)
            _render_orbit_layer(im, blobs, trails, front=False, mode="molecules", frame=f, alpha=0.42)
            cells = _build_mad_cells(arm_l="droop", arm_r="droop", hair_mode="droop", eyes="tired", mood_tint="tired", mood_amt=1.0, squash=sq)
            _paint_sprite(im, cells, cx=75, foot_y=107)
            _render_orbit_layer(im, blobs, trails, front=True, mode="molecules", frame=f, alpha=0.42)
        return _render_seq(draw, n), (0, n - 1), 80

    def render_closed():
        n = 30
        z_glyph = ("####", "..#.", ".#..", "####")
        def draw(im, f: int) -> None:
            ph = f / n
            breath = 0.5 + 0.5 * math.sin(2.0 * math.pi * ph)
            sq = 1 if breath > 0.55 else 0
            cells = _build_mad_cells(arm_l="droop", arm_r="droop", hair_mode="droop", eyes="sleep", mood_tint="closed", mood_amt=1.0, squash=sq, sleeping=True)
            _paint_sprite(im, cells, cx=75, foot_y=107, shadow_alpha=0.20)
            # Soft cozy green lab-nightlight pulse on the pocket vials synced to breathing
            _alpha_circle(im, 87, 89 + sq, 7, _rgba(PAL["VIAL_G_HI"], 0.10 + 0.16 * breath))
            _alpha_rect(im, 83, 87 + sq, 3, 4, _rgba(PAL["VIAL_G"], 0.45 + 0.35 * breath))
            _alpha_rect(im, 89, 87 + sq, 3, 4, _rgba(PAL["VIAL_C"], 0.45 + 0.35 * breath))
            for idx, off in enumerate((0.0, 0.46)):
                t = (ph + off) % 1.0
                zx = round(97 + t * 14 + math.sin(t * 6.28) * 2.5)
                zy = round(60 - t * 24)
                _draw_pixel_glyph(im, z_glyph, zx, zy, 2 if idx == 0 else 1, (164, 206, 242), math.sin(t * math.pi) * 0.9)
        return _render_seq(draw, n), (0, n - 1), 80

    return {
        "idle": render_idle,
        "thinking": render_thinking,
        "typing": render_typing,
        "working": render_working,
        "exploring": render_exploring,
        "running": render_running,
        "delegating": render_delegating,
        "asking": render_asking,
        "listening": render_listening,
        "watching": render_watching,
        "closed": render_closed,
        "angry": render_angry,
        "canceled": render_canceled,
        "dance": render_dance,
        "done": render_done,
        "error": render_error,
        "happy": render_happy,
        "sad": render_sad,
        "tired": render_tired,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--states", help="Optional comma-separated list of states to render (default: all)")
    args = ap.parse_args()

    validate_palettes()
    work_dir = ROOT / ".atom-skin-work" / "mad-scientist"
    frames_root = work_dir / "frames"
    if not work_dir.is_dir():
        raise SystemExit(f"Workspace not initialized: {work_dir}. Run skin_pipeline.py init first.")

    renderers = build_renderers()
    selected = None
    if args.states:
        selected = [s.strip() for s in args.states.split(",") if s.strip()]
        bad = [s for s in selected if s not in renderers]
        if bad:
            raise SystemExit(f"Unknown states: {', '.join(bad)}")

    for state in (selected if selected is not None else list(renderers.keys())):
        fn = renderers[state]
        frames, loop, dur = fn()
        sdir = frames_root / state
        sdir.mkdir(parents=True, exist_ok=True)
        for old in sdir.glob("*.png"):
            old.unlink()
        for idx, im in enumerate(frames):
            im.save(sdir / f"{idx:03d}.png")
        meta: Dict[str, object] = {
            "cols": 10,
            "loop": [int(loop[0]), int(loop[1])],
        }
        if isinstance(dur, list):
            meta["durations"] = [int(d) for d in dur]
            total_ms = sum(dur)
            dur_desc = f"per-frame ({total_ms}ms total)"
        else:
            meta["duration_ms"] = int(dur)
            total_ms = int(dur) * len(frames)
            dur_desc = f"{dur}ms ({total_ms}ms total)"
        (sdir / "state.json").write_text(json.dumps(meta) + "\n", encoding="utf-8")
        print(f"rendered {state:11s}: {len(frames):2d} frames, loop={meta['loop']}, {dur_desc}")
    return 0


validate_palettes()

if __name__ == "__main__":
    raise SystemExit(main())
