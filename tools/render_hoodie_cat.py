#!/usr/bin/env python3
"""Render the 'neon-cat' skin (Cozy Hoodie Cat): all 19 state sheets.

A chibi pixel-art cat in an oversized navy hoodie with a glowing atom logo and
lavender headphones, drawn in the same style as the Cozy Chibi skin. The poses
are cut from three Gemini-drawn pose sheets (white background, 2x2 grid each):

  art/hoodie_cat_poses_1.jpg   sit, blink, happy, typing
  art/hoodie_cat_poses_2.jpg   sad, angry, think, ask
  art/hoodie_cat_poses_3.jpg   sleep, walk, tired, dance

Processing keeps the runtime contract of atom_inject.js:
  * fur hues are pulled into the mood-recolour band (196..226 deg) so angry /
    sad / thinking tints recolour the fur, while the navy hoodie (hue > 226)
    and lavender headphones keep their colour;
  * eyes are near-black blobs (< 35 per channel) around y 58..87, x 50..104,
    so the angry/sad eye tilt finds them.

Props (hearts, Zzz, laptop sparks, moth, mug, ...) are drawn as crisp pixel
art on top of each frame.

Atom signature (MAKING_SKINS.md): Atom's five Gemini electrons orbit the cat in
idle, listening and watching, spin fast on steep orbits in thinking, and form
Atom's 5-dot loading bar above the ears in typing.

Usage:
  python3 tools/render_hoodie_cat.py                 # all 19 states
  python3 tools/render_hoodie_cat.py idle dance      # specific states
  python3 tools/render_hoodie_cat.py --preview out.png --anim out.gif

Needs Pillow + numpy (asset authoring only; nothing here ships at runtime).
"""

from __future__ import annotations

import argparse
import colorsys
import json
import math
import random
import sys
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ART = ROOT / "art"
OUT_DIR = ROOT / "assets" / "neon-cat"

FW, FH, COLS = 150, 120, 10
K = 3                      # working supersample factor for the sprite layer
FOOT_Y = 115               # feet baseline in the 150x120 frame
SIT_H = 80                 # on-screen height of the idle sit pose (ear tip to feet)
TAU = 2.0 * math.pi

SKIN_META = {
    "name": "Atomic Neon Cat",
    "tagline": "Cozy hoodie cat · glowing atom logo · nine half-lives",
    "accent": "#22d3ee",
    "order": 5,
}

# state -> (frames, (loop start, loop end), ms per frame); same timing as the other skins.
SPEC: Dict[str, Tuple[int, Tuple[int, int], int]] = {
    "idle": (30, (0, 29), 100),
    "listening": (30, (0, 29), 100),
    "thinking": (44, (7, 36), 100),
    "typing": (50, (7, 36), 100),
    "working": (40, (5, 34), 100),
    "exploring": (40, (5, 34), 100),
    "running": (40, (5, 34), 100),
    "delegating": (40, (5, 34), 100),
    "asking": (36, (4, 29), 100),
    "watching": (30, (0, 29), 100),
    "done": (36, (0, 35), 100),
    "happy": (36, (0, 35), 100),
    "dance": (40, (5, 34), 65),
    "sad": (42, (6, 35), 100),
    "angry": (42, (6, 35), 100),
    "error": (30, (0, 29), 100),
    "canceled": (30, (0, 29), 100),
    "tired": (30, (0, 29), 100),
    "closed": (30, (0, 29), 100),
}

# pose name -> (sheet, quadrant: 0 TL, 1 TR, 2 BL, 3 BR)
POSES = {
    "sit": (1, 0), "blink": (1, 1), "happy": (1, 2), "typing": (1, 3),
    "sad": (2, 0), "angry": (2, 1), "think": (2, 2), "ask": (2, 3),
    "sleep": (3, 0), "walk": (3, 1), "tired": (3, 2), "dance": (3, 3),
}

Color = Tuple[int, int, int]
EYE: Color = (8, 10, 18)
OUTLINE: Color = (16, 20, 48)
WHITE: Color = (240, 248, 255)
CYAN: Color = (80, 230, 245)
PINK: Color = (255, 120, 170)
RED: Color = (255, 72, 72)
YELLOW: Color = (255, 222, 90)
LAVENDER: Color = (196, 160, 246)
GREEN: Color = (120, 240, 150)
ORANGE: Color = (255, 160, 70)
WATER: Color = (130, 205, 255)
GREY: Color = (150, 158, 176)


def smooth(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def tri(p: float) -> float:
    """0 -> 1 -> 0 over p in [0, 1)."""
    p %= 1.0
    return 1 - abs(2 * p - 1)


# --- pose extraction ---------------------------------------------------------

def _grow(mask: np.ndarray, seed: np.ndarray) -> np.ndarray:
    """Flood `seed` through `mask` (4-connected) until stable."""
    cur = seed & mask
    while True:
        nxt = cur.copy()
        nxt[1:] |= cur[:-1]
        nxt[:-1] |= cur[1:]
        nxt[:, 1:] |= cur[:, :-1]
        nxt[:, :-1] |= cur[:, 1:]
        nxt &= mask
        if (nxt == cur).all():
            return cur
        cur = nxt


def _components(mask: np.ndarray) -> List[np.ndarray]:
    """Connected components of a boolean mask (4-connected), as index arrays."""
    h, w = mask.shape
    seen = np.zeros_like(mask)
    out = []
    ys, xs = np.nonzero(mask)
    for y0, x0 in zip(ys, xs):
        if seen[y0, x0]:
            continue
        stack = [(y0, x0)]
        seen[y0, x0] = True
        pts = []
        while stack:
            y, x = stack.pop()
            pts.append((y, x))
            for yy, xx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= yy < h and 0 <= xx < w and mask[yy, xx] and not seen[yy, xx]:
                    seen[yy, xx] = True
                    stack.append((yy, xx))
        out.append(np.array(pts))
    return out


def _erode(mask: np.ndarray, n: int) -> np.ndarray:
    m = mask.copy()
    for _ in range(n):
        e = m.copy()
        e[1:] &= m[:-1]
        e[:-1] &= m[1:]
        e[:, 1:] &= m[:, :-1]
        e[:, :-1] &= m[:, 1:]
        m = e
    return m


def _hue_fix(rgb: np.ndarray, logo: Optional[np.ndarray] = None,
             eyes: Optional[np.ndarray] = None) -> np.ndarray:
    """Pull cyan fur into the 196..226 deg mood band and crush eye blacks.

    `logo` marks the chest atom logo: it stays neon cyan (outside the band) so
    mood tints leave it glowing."""
    f = rgb.astype(np.float32) / 255.0
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    mx = f.max(-1)
    mn = f.min(-1)
    d = mx - mn
    s = np.where(mx > 0, d / np.maximum(mx, 1e-6), 0)
    h = np.zeros_like(mx)
    nz = d > 1e-6
    rm = nz & (mx == r)
    gm = nz & (mx == g) & ~rm
    bm = nz & ~rm & ~gm
    h[rm] = ((g - b)[rm] / d[rm]) % 6
    h[gm] = (b - r)[gm] / d[gm] + 2
    h[bm] = (r - g)[bm] / d[bm] + 4
    h *= 60.0
    # fur: 165..214 deg -> 197..207 deg (blue band), keep sat, lift val a touch
    fur = (h >= 165) & (h <= 214) & (s > 0.25)
    if logo is not None:
        fur &= ~logo
    t = np.clip((h - 165) / (214 - 165), 0, 1)
    h2 = np.where(fur, 197 + t * 10, h)
    s2 = np.where(fur, np.maximum(s, 0.4), s)
    mx = np.where(fur, np.minimum(1.0, mx * 1.06), mx)
    # eyes: very dark pixels -> crisp near-black
    dark = mx < 0.24
    v2 = mx
    hh = (h2 / 60.0) % 6
    i = np.floor(hh)
    ff = hh - i
    p = v2 * (1 - s2)
    q = v2 * (1 - s2 * ff)
    tt = v2 * (1 - s2 * (1 - ff))
    i = i.astype(int)
    out = np.zeros_like(f)
    for k, (rr, gg, bb) in enumerate(((v2, tt, p), (q, v2, p), (p, v2, tt), (p, q, v2), (tt, p, v2), (v2, p, q))):
        m = i == k
        out[..., 0][m] = rr[m]
        out[..., 1][m] = gg[m]
        out[..., 2][m] = bb[m]
    out = np.where(fur[..., None], out, f)
    if logo is not None:
        neon = np.array(CYAN, np.float32) / 255.0
        glow = np.clip(0.55 + 0.6 * mx, 0, 1.15)[..., None] * neon
        out = np.where(logo[..., None], np.clip(glow, 0, 1), out)
    # only the eyes may be near-black (the runtime eye tilt looks for them);
    # every other dark pixel becomes navy outline, which it ignores.
    out = np.where(dark[..., None], np.array(OUTLINE, np.float32) / 255.0, out)
    if eyes is not None:
        out = np.where((eyes & (mx < 0.5))[..., None], np.array(EYE, np.float32) / 255.0, out)
    return np.clip(out * 255 + 0.5, 0, 255).astype(np.uint8)


@lru_cache(maxsize=None)
def _sheet(n: int) -> np.ndarray:
    return np.asarray(Image.open(ART / f"hoodie_cat_poses_{n}.jpg").convert("RGB"))


@lru_cache(maxsize=None)
def pose_src(name: str) -> Image.Image:
    """Cut one pose out of its sheet: RGBA, tight bbox, white background removed."""
    sheet_n, quad = POSES[name]
    arr = _sheet(sheet_n)
    H, W = arr.shape[:2]
    qy, qx = divmod(quad, 2)
    sub = arr[qy * H // 2:(qy + 1) * H // 2, qx * W // 2:(qx + 1) * W // 2]
    f = sub.astype(np.int16)
    mx, mn = f.max(-1), f.min(-1)
    whiteish = (mn > 196) & (mx - mn < 40)
    border = np.zeros_like(whiteish)
    border[0, :] = border[-1, :] = border[:, 0] = border[:, -1] = True
    bg = _grow(whiteish, border)
    # enclosed white gaps (between tail and body, under arms) are background too;
    # small ones are eye sparkles and stay.
    for comp in _components(whiteish & ~bg):
        if len(comp) > 500:
            bg[comp[:, 0], comp[:, 1]] = True
    fg = ~bg
    # drop specks (JPEG noise) and keep the big blob(s)
    comps = _components(_erode(fg, 1))
    keep = np.zeros_like(fg)
    big = max(len(c) for c in comps)
    for c in comps:
        if len(c) > big * 0.02:
            keep[c[:, 0], c[:, 1]] = True
    fg = fg & _grow(fg, keep)
    fg = _erode(fg, 2)  # trim the light JPEG fringe
    ys, xs = np.nonzero(fg)
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    crop = sub[y0:y1, x0:x1]
    logo = None if name == "sleep" else _logo_mask(crop, fg[y0:y1, x0:x1])  # hood up: no logo
    rgb = _hue_fix(crop, logo, _src_eyes(crop, fg[y0:y1, x0:x1]))
    a = (fg[y0:y1, x0:x1] * 255).astype(np.uint8)
    return Image.fromarray(np.dstack([rgb, a]), "RGBA")


def _src_eyes(crop: np.ndarray, fg: np.ndarray) -> Optional[np.ndarray]:
    """Two round dark blobs at the same height in the head: the open eyes."""
    dark = fg & (crop.max(-1) < 62)
    h, w = dark.shape
    dark[int(h * 0.6):] = False
    blobs = []
    for c in _components(dark):
        if not 120 <= len(c) <= 3000:
            continue
        y0, x0 = c.min(0)
        y1, x1 = c.max(0)
        bw, bh = x1 - x0 + 1, y1 - y0 + 1
        if 10 <= bw <= 60 and 10 <= bh <= 60 and 0.55 <= bw / bh <= 1.8 and len(c) > 0.45 * bw * bh:
            blobs.append((c, (y0 + y1) / 2, (x0 + x1) / 2))
    for i in range(len(blobs)):
        for j in range(i + 1, len(blobs)):
            if abs(blobs[i][1] - blobs[j][1]) < h * 0.04 and abs(blobs[i][2] - blobs[j][2]) > w * 0.12:
                m = np.zeros_like(dark)
                for c in (blobs[i][0], blobs[j][0]):
                    y0, x0 = c.min(0)
                    y1, x1 = c.max(0)
                    m[y0:y1 + 1, x0:x1 + 1] = True  # whole box, sparkle included
                return m
    return None


def _logo_mask(crop: np.ndarray, fg: np.ndarray) -> np.ndarray:
    """Cyan pixels sitting on the navy hoodie chest: the atom logo."""
    f = crop.astype(np.int16)
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    cyan = fg & (g > 110) & (b > 140) & (r < 150) & (g > r + 40)
    navy = fg & (b > r + 25) & (f.max(-1) < 140) & (g < 110)
    h, w = cyan.shape
    # a cyan pixel belongs to the logo when navy surrounds it on most sides
    rad = max(6, h // 40)
    hits = np.zeros((h, w), np.int8)
    for dy, dx in ((-rad, 0), (rad, 0), (0, -rad), (0, rad)):
        sh = np.zeros_like(navy)
        ys = slice(max(0, dy), h + min(0, dy))
        yd = slice(max(0, -dy), h + min(0, -dy))
        xs = slice(max(0, dx), w + min(0, dx))
        xd = slice(max(0, -dx), w + min(0, -dx))
        sh[yd, xd] = navy[ys, xs] | cyan[ys, xs]
        hits += sh
    cand = cyan & (hits >= 4)
    grown = cand.copy()
    for _ in range(5):
        g2 = grown.copy()
        g2[1:] |= grown[:-1]
        g2[:-1] |= grown[1:]
        g2[:, 1:] |= grown[:, :-1]
        g2[:, :-1] |= grown[:, 1:]
        grown = g2
    mask = np.zeros_like(cyan)
    t = max(6, h // 50)
    best = None
    for c in _components(grown):
        y0, x0 = c.min(0)
        y1, x1 = c.max(0)
        if len(c) < 60:
            continue
        sides = (navy[max(0, y0 - t):y0, x0:x1 + 1], navy[y1 + 1:y1 + 1 + t, x0:x1 + 1],
                 navy[y0:y1 + 1, max(0, x0 - t):x0], navy[y0:y1 + 1, x1 + 1:x1 + 1 + t])
        if x1 - x0 > 0.24 * w or not all(sd.size and sd.mean() > 0.45 for sd in sides):
            continue
        off = abs((x0 + x1) / 2 - w / 2)
        if best is None or off < best[0]:
            best = (off, c)
    if best is not None:
        c = best[1]
        mask[c[:, 0], c[:, 1]] = True
        mask &= cand
    return mask


def _scale() -> float:
    return SIT_H * K / pose_src("sit").height


def _resize(img: Image.Image, size: Tuple[int, int]) -> Image.Image:
    return img.convert("RGBa").resize(size, Image.LANCZOS).convert("RGBA")


@lru_cache(maxsize=None)
def pose(name: str, variant: str = "") -> Image.Image:
    """Pose at K x working scale. variant: '' | 'blink' | 'look_l' | 'look_r' | 'look_u'."""
    src = pose_src(name)
    s = _scale()
    img = _resize(src, (max(1, round(src.width * s)), max(1, round(src.height * s))))
    if variant:
        img = _eye_variant(img, variant)
    return img


def _eye_boxes(img: Image.Image) -> Optional[List[Tuple[int, int, int, int]]]:
    """Two near-black eye blobs in the head half of a pose (working scale)."""
    a = np.asarray(img)
    dark = (a[..., 3] > 200) & (a[..., :3].max(-1) < 40)
    h = a.shape[0]
    dark[int(h * 0.62):] = False
    blobs = []
    for c in _components(dark):
        if len(c) < 20 * K:
            continue
        y0, x0 = c.min(0)
        y1, x1 = c.max(0)
        w, hh = x1 - x0 + 1, y1 - y0 + 1
        if 2 * K <= w <= 14 * K and 2 * K <= hh <= 14 * K:
            blobs.append((len(c), (int(x0), int(y0), int(x1) + 1, int(y1) + 1)))
    blobs.sort(reverse=True)
    best = None
    for i in range(len(blobs)):
        for j in range(i + 1, len(blobs)):
            A, B = blobs[i][1], blobs[j][1]
            if abs((A[1] + A[3]) - (B[1] + B[3])) <= 6 * K and abs((A[0] + A[2]) - (B[0] + B[2])) >= 16 * K:
                best = sorted([A, B])
                break
        if best:
            break
    return best


def _fur_around(a: np.ndarray, box: Tuple[int, int, int, int]) -> np.ndarray:
    x0, y0, x1, y1 = box
    pad = 2 * K
    ring = a[max(0, y0 - pad):y1 + pad, max(0, x0 - pad):x1 + pad].reshape(-1, 4)
    ring = ring[(ring[:, 3] > 200) & (ring[:, :3].max(1) > 90)]
    if not len(ring):
        return np.array([70, 170, 230, 255], np.uint8)
    return np.median(ring, axis=0).astype(np.uint8)


def _eye_variant(img: Image.Image, variant: str) -> Image.Image:
    boxes = _eye_boxes(img)
    if not boxes:
        return img
    a = np.asarray(img).copy()
    patches = [a[y0:y1, x0:x1].copy() for (x0, y0, x1, y1) in boxes]
    for box in boxes:
        x0, y0, x1, y1 = box
        a[y0:y1, x0:x1] = _fur_around(a, box)
    out = Image.fromarray(a, "RGBA")
    d = ImageDraw.Draw(out)
    for (x0, y0, x1, y1), patch in zip(boxes, patches):
        if variant == "blink":
            cy = (y0 + y1) / 2 + K
            pts = [(x0 + (x1 - x0) * u / 8, cy - math.sin(u / 8 * math.pi) * 1.2 * K) for u in range(9)]
            d.line(pts, fill=EYE + (255,), width=int(1.6 * K))
        else:
            dx, dy = {"look_l": (-2 * K, 0), "look_r": (2 * K, 0), "look_u": (0, -2 * K)}[variant]
            p = Image.fromarray(patch, "RGBA")
            out.alpha_composite(p, (x0 + dx, y0 + dy))
    return out


# --- frame composition -------------------------------------------------------

class Frame:
    """One 150x120 frame: a K x sprite layer, then crisp 1x props on top."""

    def __init__(self) -> None:
        self.hi = Image.new("RGBA", (FW * K, FH * K), (0, 0, 0, 0))
        self.back: List[Callable[[ImageDraw.ImageDraw, Image.Image], None]] = []
        self.front: List[Callable[[ImageDraw.ImageDraw, Image.Image], None]] = []

    def sprite(self, img: Image.Image, cx: float = 75, foot: float = FOOT_Y, *, rot: float = 0.0,
               sx: float = 1.0, sy: float = 1.0, flip: bool = False, alpha: float = 1.0,
               anchor_x: float = 0.5) -> Tuple[float, float]:
        """Place a working-scale sprite with its feet centre at (cx, foot) in frame px.

        Returns the sprite's top-left corner in frame px (before rotation)."""
        if flip:
            img = img.transpose(Image.FLIP_LEFT_RIGHT)
            anchor_x = 1 - anchor_x
        if sx != 1.0 or sy != 1.0:
            img = _resize(img, (max(1, round(img.width * sx)), max(1, round(img.height * sy))))
        w, h = img.size
        px, py = anchor_x * w, h  # pivot at the feet
        base = ((cx * K - px) / K, (foot * K - py) / K)
        if rot:
            pad = max(w, h)
            canvas = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
            canvas.paste(img, (pad, pad))
            canvas = canvas.convert("RGBa").rotate(rot, resample=Image.BICUBIC, center=(pad + px, pad + py)).convert("RGBA")
            img, px, py = canvas, pad + px, pad + py
        if alpha < 1.0:
            arr = np.asarray(img).copy()
            arr[..., 3] = (arr[..., 3] * alpha).astype(np.uint8)
            img = Image.fromarray(arr, "RGBA")
        self.hi.alpha_composite(img, (round(cx * K - px), round(foot * K - py)))
        return base

    def shadow(self, cx: float = 75, foot: float = FOOT_Y, rx: float = 22, a: float = 0.32) -> None:
        def f(d: ImageDraw.ImageDraw, _im: Image.Image) -> None:
            d.ellipse((cx - rx, foot - 2.5, cx + rx, foot + 2.5), fill=(0, 0, 10, round(255 * a)))
        self.back.append(f)

    def under(self, fn) -> None:
        self.back.append(fn)

    def over(self, fn) -> None:
        self.front.append(fn)

    def render(self) -> Image.Image:
        out = Image.new("RGBA", (FW, FH), (0, 0, 0, 0))
        ov = Image.new("RGBA", (FW, FH), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)
        for fn in self.back:
            fn(d, ov)
        out.alpha_composite(ov)
        spr = self.hi.convert("RGBa").resize((FW, FH), Image.BOX).convert("RGBA")
        arr = np.asarray(spr).copy()
        al = arr[..., 3]
        arr[..., 3] = np.where(al >= 120, 255, 0).astype(np.uint8)
        out.alpha_composite(Image.fromarray(arr, "RGBA"))
        ov = Image.new("RGBA", (FW, FH), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)
        for fn in self.front:
            fn(d, ov)
        out.alpha_composite(ov)
        return out


# --- crisp 1x pixel props -----------------------------------------------------

BMP = {
    "heart": [".XX.XX.", "XXXXXXX", "XXXXXXX", ".XXXXX.", "..XXX..", "...X..."],
    "heart_s": ["X.X", "XXX", ".X."],
    "note": ["..XXX", "..X.X", "..X.X", "..X..", "XXX..", "XXX.."],
    "q": [".XXX.", "XX.XX", "...XX", "..XX.", "..XX.", ".....", "..XX.", "..XX."],
    "z": ["XXXX", "..X.", ".X..", "XXXX"],
    "spark": ["..X..", "..X..", "XXXXX", "..X..", "..X.."],
    "plus": [".X.", "XXX", ".X."],
    "drop": ["..X..", ".XXX.", "XXXXX", "XXXXX", ".XXX."],
    "vein": ["XXX.XXX", "X.....X", "X.....X", ".......", "X.....X", "X.....X", "XXX.XXX"],
    "mug": ["XXXXXX..", "XXXXXXXX", "XXXXXX.X", "XXXXXX.X", "XXXXXXXX", "XXXXXX..", ".XXXX..."],
    "moth": ["XX...XX", "XXX.XXX", ".XXXXX.", "..XXX..", ".XX.XX."],
    "puff": [".XX.XX.", "XXXXXXX", "XXXXXXX", ".XXXXX."],
    "puff_s": [".XX.", "XXXX", ".XX."],
    "moth_up": [".......", "XX...XX", ".XXXXX.", "..XXX..", "......."],
}


def stamp(d: ImageDraw.ImageDraw, key: str, x: float, y: float, color: Color, a: float = 1.0,
          outline: bool = True, flip: bool = False) -> None:
    """Draw a bitmap with a dark 1px outline; (x, y) is its centre."""
    if a <= 0.02:
        return
    rows = BMP[key]
    h, w = len(rows), len(rows[0])
    x0, y0 = round(x - w / 2), round(y - h / 2)
    pts = [(c, r) for r, row in enumerate(rows) for c, ch in enumerate(row) if ch == "X"]
    if flip:
        pts = [(w - 1 - c, r) for c, r in pts]
    al = round(255 * max(0.0, min(1.0, a)))
    if outline:
        ring = {(c + dx, r + dy) for c, r in pts for dx in (-1, 0, 1) for dy in (-1, 0, 1)} - set(pts)
        for c, r in ring:
            d.point((x0 + c, y0 + r), fill=OUTLINE + (round(al * 0.85),))
    for c, r in pts:
        d.point((x0 + c, y0 + r), fill=color + (al,))


def px(d: ImageDraw.ImageDraw, x: float, y: float, color: Color, a: float = 1.0, size: int = 1) -> None:
    if a <= 0.02:
        return
    x, y = round(x), round(y)
    d.rectangle((x, y, x + size - 1, y + size - 1), fill=color + (round(255 * min(1.0, a)),))


def confetti(d: ImageDraw.ImageDraw, p: float, n: int = 6, seed: int = 7, a: float = 1.0,
             box: Tuple[int, int, int, int] = (30, 14, 120, 100)) -> None:
    """The chibi's soft floating pixel motes, kept off the cat's body."""
    rnd = random.Random(seed)
    cols = (CYAN, PINK, YELLOW, GREEN, LAVENDER, ORANGE)
    for k in range(n):
        x = rnd.uniform(box[0], box[2])
        y = rnd.uniform(box[1], box[3])
        ph = rnd.random()
        tw = 0.5 + 0.5 * math.sin(TAU * (p + ph))
        yy = y - 4 * math.sin(TAU * (p + ph))
        if abs(x - 75) < 30 and 28 < yy < 114:
            x += 36 if x > 75 else -36
        px(d, x, yy, cols[k % len(cols)], a * (0.35 + 0.55 * tw), 2)


def gear(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, ang: float, color: Color, a: float = 1.0) -> None:
    al = round(255 * a)
    pts = []
    for k in range(16):
        t = ang + k * TAU / 16
        rr = r if k % 2 == 0 else r * 0.72
        pts.append((cx + rr * math.cos(t), cy + rr * math.sin(t)))
    d.polygon(pts, fill=color + (al,), outline=OUTLINE + (al,))
    d.ellipse((cx - r * 0.3, cy - r * 0.3, cx + r * 0.3, cy + r * 0.3), fill=OUTLINE + (al,))


def atom_icon(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, spin: float, a: float = 1.0) -> None:
    al = round(255 * a)
    for k in range(3):
        t0 = spin + k * math.pi / 3
        pts = []
        for j in range(25):
            u = j / 24 * TAU
            x, y = r * math.cos(u), r * 0.38 * math.sin(u)
            pts.append((cx + x * math.cos(t0) - y * math.sin(t0), cy + x * math.sin(t0) + y * math.cos(t0)))
        d.line(pts, fill=(40, 170, 220, al), width=1)
    u = spin * 3
    ex, ey = r * math.cos(u), r * 0.38 * math.sin(u)
    px(d, cx + ex * math.cos(spin) - ey * math.sin(spin) - 1, cy + ex * math.sin(spin) + ey * math.cos(spin) - 1, PINK, a, 2)
    px(d, cx - 1, cy - 1, (255, 190, 40), a, 2)


def thought(d: ImageDraw.ImageDraw, x: float, y: float, a: float, spin: float) -> None:
    al = round(255 * a)
    for dx, dy, r in ((0, 0, 1.5), (5, -6, 2.5)):
        d.ellipse((x + dx - r, y + dy - r, x + dx + r, y + dy + r), fill=WHITE + (al,), outline=OUTLINE + (al,))
    bx, by = x + 18, y - 20
    d.ellipse((bx - 14, by - 11, bx + 14, by + 11), fill=WHITE + (al,), outline=OUTLINE + (al,))
    atom_icon(d, bx, by, 9, spin, a)


# --- Atom's electrons -----------------------------------------------------------
# The skin's Atom signature (MAKING_SKINS.md): Atom's five Gemini electrons orbit
# the cat. Colour, tilt, orbit radii (already scaled 0.5x onto 150x120) and start
# angle mirror tools/render_gemini_typing.ELECTRONS, which needs cairo and so is
# not imported here. Blob sizes and trails match tools/render_v2.py.

# (colour, tilt deg, rx, ry, phi0 rad)
ELECTRONS: Tuple[Tuple[Color, float, float, float, float], ...] = (
    ((100, 248, 255), -22.0, 43.0, 14.0, math.radians(140.0)),
    ((110, 192, 255), +20.0, 41.0, 13.0, math.radians(210.0)),
    ((198, 146, 255), -12.0, 45.0, 15.0, math.radians(280.0)),
    ((255, 118, 230), +16.0, 43.0, 14.0, math.radians(350.0)),
    ((255, 236, 108), -26.0, 41.0, 12.0, math.radians(60.0)),
)
E_REV = (+1, -1, +1, -1, +1)                       # render_v2.IDLE_REV
THINK_TILTS = (-34.0, +38.0, -18.0, +44.0, -42.0)  # render_v2.THINK_TILTS
WAVE_X = (47.0, 61.0, 75.0, 89.0, 103.0)           # render_v2.ATOM_WAVE_X
WAVE_Y = 24.0                                      # loading bar just above the ears
ORBIT = (75.0, 80.0)                               # orbit centre: the cat's chest
RX_CAT = 1.15                                      # the cat is wider than Atom

Blob = Tuple[float, int, float, float, int]  # (depth, electron, x, y, size 0..3)


def _orbit_point(ax: float, ay: float, rx: float, ry: float, tilt_deg: float,
                 th: float) -> Tuple[float, float, float]:
    lx, ly = rx * math.cos(th), ry * math.sin(th)
    t = math.radians(tilt_deg)
    return ax + lx * math.cos(t) - ly * math.sin(t), ay + lx * math.sin(t) + ly * math.cos(t), math.sin(th)


def _size_from_depth(ez: float) -> int:
    return 0 if ez < -0.25 else 1 if ez < 0.15 else 2 if ez < 0.55 else 3


def _size_from_score(s: float) -> int:
    return 0 if s < 0.22 else 1 if s < 0.50 else 2 if s < 0.78 else 3


def _bar_score(k: int, p: float) -> float:
    """render_gemini_typing.loading_bar_score over one fill -> hold -> drain cycle (p 0..1)."""
    if p < 0.50:
        return smooth((p - k * 0.075) / 0.18)
    if p < 0.58:
        return 1.0
    return 1.0 - smooth((p - 0.58 - k * 0.065) / 0.16)


def orbits(phase: float, *, ax: float = ORBIT[0], ay: float = ORBIT[1], rx: float = RX_CAT,
           ry: float = 1.0, tilts: Optional[Sequence[float]] = None, max_size: int = 3,
           trail: Sequence[Tuple[float, int]] = ((0.04, 2),)) -> Tuple[List[Blob], List[Blob]]:
    """Electron blobs and trail squares at orbit phase (whole revs per loop)."""
    blobs: List[Blob] = []
    trails: List[Blob] = []
    for k, (_, tilt, erx, ery, phi0) in enumerate(ELECTRONS):
        tl = tilts[k] if tilts is not None else tilt
        th = phi0 + E_REV[k] * TAU * phase
        x, y, ez = _orbit_point(ax, ay, erx * rx, ery * ry, tl, th)
        blobs.append((ez, k, x, y, min(max_size, _size_from_depth(ez))))
        for lag, sz in trail:
            tx, ty, tez = _orbit_point(ax, ay, erx * rx, ery * ry, tl, th - E_REV[k] * TAU * lag)
            trails.append((tez, k, tx, ty, sz))
    return blobs, trails


def blob(d: ImageDraw.ImageDraw, x: float, y: float, size: int, color: Color, a: float = 1.0) -> None:
    """Atom's rounded pixel electron: 3x3 dot, 5x5 plus, 7x7 and 9x9 rounded blobs."""
    if a <= 0.02:
        return
    cx, cy = round(x), round(y)
    fill = color + (round(255 * min(1.0, a)),)
    rects = {
        0: ((-1, -1, 1, 1),),
        1: ((-1, -2, 1, 2), (-2, -1, 2, 1)),
        2: ((-1, -3, 1, 3), (-2, -2, 2, 2), (-3, -1, 3, 1)),
        3: ((-1, -4, 1, 4), (-3, -3, 3, 3), (-4, -1, 4, 1)),
    }[max(0, min(3, size))]
    # union first so overlapping rects don't stack alpha
    pts = {(cx + u, cy + v) for x0, y0, x1, y1 in rects
           for u in range(x0, x1 + 1) for v in range(y0, y1 + 1)}
    d.point(sorted(pts), fill=fill)


def electrons(f: Frame, blobs: List[Blob], trails: List[Blob], a: float = 1.0) -> None:
    """Depth-sort the electrons: behind the cat when ez < 0, in front otherwise."""
    blobs = sorted(blobs)
    trails = sorted(trails)

    def layer(front: bool):
        def draw(d: ImageDraw.ImageDraw, _im: Image.Image) -> None:
            for ez, k, x, y, sz in trails:
                if (ez >= 0) == front and a > 0.02:
                    h = sz // 2
                    d.rectangle((round(x) - h, round(y) - h, round(x) - h + sz - 1, round(y) - h + sz - 1),
                                fill=ELECTRONS[k][0] + (round(255 * a),))
            for ez, k, x, y, sz in blobs:
                if (ez >= 0) == front:
                    blob(d, x, y, sz, ELECTRONS[k][0], a)
        return draw
    f.under(layer(False))
    f.over(layer(True))


def eye_centres(name: str, left: float, top: float) -> List[Tuple[float, float]]:
    boxes = _eye_boxes(pose(name)) or []
    return [(left + (b[0] + b[2]) / 2 / K, top + (b[1] + b[3]) / 2 / K) for b in boxes]


# --- states ---------------------------------------------------------------------
# Each takes (i, p, e): frame index, loop phase 0..1, intro/outro ease 0..1.

def breathe(p: float, amp: float = 0.012, cycles: int = 1) -> float:
    return 1 + amp * math.sin(TAU * p * cycles)


def blinking(p: float, at: Sequence[float] = (0.33, 0.8), w: float = 0.04) -> bool:
    return any(abs(((p - t + 0.5) % 1) - 0.5) < w for t in at)


def st_idle(i, p, e):
    f = Frame()
    f.shadow()
    v = "blink" if blinking(p) else ("look_l" if 0.48 < p < 0.6 else "")
    f.sprite(pose("sit", v), sy=breathe(p, cycles=2))
    electrons(f, *orbits(p))
    return f


def st_listening(i, p, e):
    f = Frame()
    f.shadow()
    tilt = 5 * math.sin(TAU * p)
    v = "blink" if blinking(p, (0.55,)) else ("look_r" if tilt < 0 else "look_l")
    f.sprite(pose("sit", v), rot=tilt, sy=breathe(p, cycles=2))
    electrons(f, *orbits(p, max_size=2))

    def waves(d, im):
        for side in (-1, 1):
            for k in range(3):
                ph = (p * 3 + k / 3) % 1
                r = 5 + ph * 10
                a = (1 - ph) * 0.9
                cx = 75 + side * 34
                bb = (cx - r, 52 - r, cx + r, 52 + r)
                start, end = (-50, 50) if side > 0 else (130, 230)
                d.arc(bb, start, end, fill=CYAN + (round(255 * a),), width=1)
    f.over(waves)
    return f


def st_thinking(i, p, e):
    f = Frame()
    f.shadow()
    f.sprite(pose("think"), rot=2.5 * math.sin(TAU * p), sy=breathe(p, cycles=2))
    # Atom's thinking: electrons swing onto steep THINK_TILTS orbits and spin
    # twice per loop with comet trails.
    tilts = [tl + (tt - tl) * e for (_, tl, *_), tt in zip(ELECTRONS, THINK_TILTS)]
    trail = ((0.03, 4), (0.06, 3), (0.09, 2)) if e > 0.5 else ((0.04, 2),)
    blobs, trails = orbits(2 * p, ay=80 - 4 * e, rx=RX_CAT + 0.12 * e, ry=1 + 0.15 * e,
                           tilts=tilts, trail=trail)
    if e > 0.5:
        blobs = [(ez, k, x, y, 3 if ez > 0.25 else sz) for ez, k, x, y, sz in blobs]
    electrons(f, blobs, trails)
    f.over(lambda d, im: thought(d, 100, 36, e, TAU * p))
    return f


def st_typing(i, p, e):
    f = Frame()
    f.shadow(rx=28)
    bob = 1 if (i // 2) % 2 and e > 0.5 else 0
    f.sprite(pose("typing", "blink" if blinking(p, (0.5,)) else ""), foot=FOOT_Y - bob)
    # Atom's typing: the electrons leave their orbits for the 5-dot loading bar
    # above the cat's ears (intro), fill and drain it twice (loop), then fly home.
    ax, ay = ORBIT
    w = e
    spin = 0.15 * (1 - e) * (1 if i < SPEC["typing"][1][0] else -1)
    blobs: List[Blob] = []
    trails: List[Blob] = []
    for k, (_, tilt, erx, ery, phi0) in enumerate(ELECTRONS):
        th = phi0 + E_REV[k] * TAU * spin
        ox, oy, ez = _orbit_point(ax, ay, erx * RX_CAT, ery, tilt, th)
        dx, dy = ox - ax, oy - ay
        dist = math.hypot(dx, dy) + 1e-6
        side = -1.0 if WAVE_X[k] < ax else 1.0
        push = (11.0 + 15.0 * max(0.0, min(1.0, (oy - (ay - 10)) / 25))) * w * (1 - w)
        x = ox + (WAVE_X[k] - ox) * w + side * push
        y = oy + (WAVE_Y - oy) * w + dy / dist * 6.0 * w * (1 - w)
        bar = _bar_score(k, (2 * p) % 1) if e >= 1 else 0.0
        if w <= 0.01:
            sz = _size_from_depth(ez)
        elif w >= 0.99:
            sz = _size_from_score(bar)
        else:
            sz = _size_from_score(max(0.0, min(1.0, (ez + 0.65) / 1.4)) * (1 - w) + bar * w)
        blobs.append((ez + (1 - ez) * w, k, x, y, sz))
        if w < 0.25:
            tx, ty, tez = _orbit_point(ax, ay, erx * RX_CAT, ery, tilt, th - E_REV[k] * TAU * 0.04)
            trails.append((tez, k, tx, ty, 2))
    electrons(f, blobs, trails)

    def code(d, im):
        rnd = random.Random(11)
        cols = (CYAN, PINK, YELLOW, GREEN, LAVENDER)
        for k in range(9):
            ph = (p * 2 + rnd.random()) % 1
            x = 104 + rnd.uniform(-10, 14) + ph * rnd.uniform(-4, 6)
            y = 80 - ph * 34
            w = rnd.choice((2, 3, 4))
            a = e * (1 - ph) * min(1.0, ph * 6)
            if a > 0.02:
                d.rectangle((round(x), round(y), round(x) + w - 1, round(y)), fill=cols[k % 5] + (round(255 * a),))
    f.over(code)
    return f


def st_working(i, p, e):
    f = Frame()
    f.shadow(rx=28)
    bob = 1 if (i // 3) % 2 else 0
    v = "blink" if blinking(p, (0.2, 0.65)) else ("look_u" if 0.35 < p < 0.5 else "")
    f.sprite(pose("typing", v), foot=FOOT_Y - bob)

    def gears(d, im):
        gear(d, 110, 28, 8, TAU * p, LAVENDER, e)
        gear(d, 122, 17, 5.5, -TAU * p * 1.45 + 0.2, CYAN, e)
        for k in range(3):
            on = (i // 3 + k) % 3 == 0
            px(d, 103 + k * 6, 43, YELLOW if on else GREY, e * (1 if on else 0.5), 2)
    f.over(gears)
    return f


def magnifier(d, x, y, a, flip=False):
    al = round(255 * a)
    hx = x + (-7 if flip else 7)
    d.line((x + (-3 if flip else 3), y + 3, hx, y + 9), fill=(150, 98, 60, al), width=3)
    d.ellipse((x - 6, y - 6, x + 6, y + 6), fill=(190, 235, 255, round(al * 0.45)), outline=OUTLINE + (al,), width=1)
    d.ellipse((x - 5, y - 5, x + 5, y + 5), outline=YELLOW + (al,), width=1)
    px(d, x - 3, y - 3, WHITE, a, 2)


def st_exploring(i, p, e):
    f = Frame()
    u = math.sin(TAU * p)
    vel = math.cos(TAU * p)
    cx = 75 + 18 * u * e
    left = vel < 0
    step = abs(math.sin(TAU * p * 6)) * 2
    f.shadow(cx=cx, rx=20)
    f.sprite(pose("walk"), cx=cx, foot=FOOT_Y - step, flip=left, rot=(1 if left else -1) * 2 * math.sin(TAU * p * 6))
    gx = cx + (-36 if left else 36)
    f.over(lambda d, im: magnifier(d, gx, 80 - step + 2 * math.sin(TAU * p * 3), e, left))
    return f


def st_running(i, p, e):
    f = Frame()
    step = abs(math.sin(TAU * p * 8)) * 4 * e
    f.shadow(cx=68, rx=18 + step)
    f.sprite(pose("walk"), cx=68, foot=FOOT_Y - step, rot=-5 * e)

    def fx(d, im):
        rnd = random.Random(5)
        for k in range(6):
            ph = (p * 4 + rnd.random()) % 1
            y = rnd.uniform(60, 108)
            x = 40 - ph * 36
            ln = rnd.choice((6, 9, 12))
            d.line((x, y, x + ln, y), fill=WHITE + (round(255 * e * (1 - ph) * 0.8),), width=1)
        lx = 130 + 6 * math.sin(TAU * p * 5) + 3 * math.sin(TAU * p * 13)
        ly = 108 + 2 * math.sin(TAU * p * 7)
        d.ellipse((lx - 3, ly - 3, lx + 3, ly + 3), fill=(255, 40, 60, round(70 * e)))
        d.ellipse((lx - 1.5, ly - 1.5, lx + 1.5, ly + 1.5), fill=RED + (round(255 * e),))
    f.over(fx)
    return f


def yarn(d, x, y, r, spin, a, color=PINK):
    al = round(255 * a)
    d.ellipse((x - r, y - r, x + r, y + r), fill=color + (al,), outline=OUTLINE + (al,))
    for k in range(3):
        t = spin + k * 1.05
        d.arc((x - r + 1, y - r + 1, x + r - 1, y + r - 1), math.degrees(t), math.degrees(t) + 120,
              fill=(255, 200, 225, al), width=1)


def st_delegating(i, p, e):
    f = Frame()
    f.shadow(cx=62)
    if p < 0.25:
        f.sprite(pose("ask"), cx=62)
    else:
        f.sprite(pose("sit", "look_r" if p < 0.85 else "blink"), cx=62)

    def fx(d, im):
        q = max(0.0, (p - 0.12) / 0.88)
        if p > 0.12:
            x = 98 + q * 70
            y = 108 - abs(math.sin(q * math.pi * 3)) * 10 * (1 - q)
            pts = [(98 + (x - 98) * j / 10, 110 - 1.5 * math.sin(j * 1.3)) for j in range(11)]
            d.line(pts, fill=(255, 170, 205, round(200 * e)), width=1)
            yarn(d, x, y, 5, q * 14, e)
        else:
            yarn(d, 98, 108, 5, 0, e)
    f.over(fx)
    return f


def st_asking(i, p, e):
    f = Frame()
    f.shadow()
    f.sprite(pose("ask"), rot=3 * math.sin(TAU * p), sy=breathe(p, cycles=2))
    f.over(lambda d, im: stamp(d, "q", 112, 22 - 3 * abs(math.sin(TAU * p * 2)), YELLOW, e))
    f.under(lambda d, im: confetti(d, p, 4, seed=9, a=e))
    return f


def st_watching(i, p, e):
    f = Frame()
    f.shadow()
    mx = 75 + 44 * math.sin(TAU * p)
    my = 26 + 10 * math.sin(TAU * p * 2)
    v = "look_r" if mx > 88 else "look_l" if mx < 62 else "look_u"
    if blinking(p, (0.9,)):
        v = "blink"
    f.sprite(pose("sit", v), rot=-3 * math.sin(TAU * p))
    electrons(f, *orbits(p, rx=RX_CAT * 0.95, max_size=2))

    def moth(d, im):
        flap = (i % 2) == 0
        for k, (ox, oy) in enumerate(((-6, 3), (-11, 6), (-15, 4))):  # glitter trail
            tx = mx - ox * math.cos(TAU * p) * (1 if mx > 75 else -1)
            px(d, tx, my + oy, YELLOW, 0.7 - k * 0.2)
        stamp(d, "moth" if flap else "moth_up", mx, my, (255, 236, 150), 1.0)
        px(d, mx, my, WHITE, 1.0)
    f.over(moth)
    return f


def st_done(i, p, e):
    f = Frame()
    hop = math.sin(p / 0.3 * math.pi) * 10 if p < 0.3 else 0
    land = 0.3 <= p < 0.36
    f.shadow(rx=22 - hop)
    f.sprite(pose("happy"), foot=FOOT_Y - hop, sy=0.97 if land else 1.0, sx=1.03 if land else 1.0)

    def check(d, im):
        q = smooth((p - 0.15) / 0.35)
        a1, a2, a3 = (106, 28), (113, 35), (128, 16)
        d.ellipse((103, 11, 133, 41), fill=(40, 200, 120, round(60 * q)))
        if q > 0:
            u = min(1.0, q * 2)
            d.line((a1, (a1[0] + (a2[0] - a1[0]) * u, a1[1] + (a2[1] - a1[1]) * u)), fill=GREEN + (255,), width=4)
        if q > 0.5:
            u = (q - 0.5) * 2
            d.line((a2, (a2[0] + (a3[0] - a2[0]) * u, a2[1] + (a3[1] - a2[1]) * u)), fill=GREEN + (255,), width=4)
        for k, (sx, sy) in enumerate(((30, 30), (46, 14), (122, 60), (22, 66))):
            tw = 0.5 + 0.5 * math.sin(TAU * (p * 2 + k / 4))
            stamp(d, "spark" if tw > 0.5 else "plus", sx, sy, (YELLOW, CYAN, PINK, LAVENDER)[k], q * tw)
    f.over(check)
    return f


def st_happy(i, p, e):
    f = Frame()
    b = abs(math.sin(TAU * p * 2)) * 3
    f.shadow(rx=22 - b)
    f.sprite(pose("happy"), foot=FOOT_Y - b, rot=3 * math.sin(TAU * p))

    def hearts(d, im):
        for k in range(4):
            ph = (p + k / 4) % 1
            x = (32, 116, 46, 104)[k] + 3 * math.sin(TAU * (ph * 2 + k))
            y = 70 - ph * 56
            stamp(d, "heart" if k % 2 == 0 else "heart_s", x, y, PINK if k != 2 else (255, 90, 140),
                  min(1.0, (1 - ph) * 2, ph * 6))
    f.over(hearts)
    return f


def st_dance(i, p, e):
    f = Frame()
    beat = (p * 6) % 1
    b = abs(math.sin(math.pi * beat)) * 6 * e
    flip = (p * 2) % 1 >= 0.5
    f.shadow(rx=22 - b / 2)
    f.sprite(pose("dance"), foot=FOOT_Y - b, flip=flip, rot=(-1 if flip else 1) * 5 * math.sin(TAU * p * 3) * e)

    def notes(d, im):
        cols = (PINK, YELLOW, GREEN, CYAN, LAVENDER, ORANGE)
        for k in range(5):
            ph = (p * 1.5 + k / 5) % 1
            x = (26, 122, 38, 114, 128)[k] + 4 * math.sin(TAU * (ph + k / 5))
            y = 84 - ph * 70
            stamp(d, "note", x, y, cols[(k + int(p * 6)) % 6], e * min(1.0, (1 - ph) * 2.5, ph * 6))
        confetti(d, p * 2, 8, seed=21, a=e)
    f.over(notes)
    return f


def st_sad(i, p, e):
    f = Frame()
    f.shadow(rx=24)
    l, t = f.sprite(pose("sad"), sy=breathe(p, 0.015))
    img = pose("sad")
    # teary eyes are too glossy to auto-detect; they sit at ~33% / 64% x, 37% y of the pose
    eyes = [(l + img.width / K * fx, t + img.height / K * 0.37) for fx in (0.33, 0.64)]

    def fx(d, im):
        if eyes:
            ex, ey = eyes[(i // 15) % len(eyes)]
            q = (p * 2) % 1
            stamp(d, "drop", ex + (-4 if ex < 75 else 4), ey + 4 + q * 18, WATER, e * (1 - q) * min(1.0, q * 8), outline=False)
        cx, cy = 75, 14
        al = round(220 * e)
        for dx, r in ((-9, 6), (0, 8), (9, 6)):
            d.ellipse((cx + dx - r, cy - r * 0.8, cx + dx + r, cy + r * 0.8), fill=(110, 120, 150, al))
        for k in range(4):
            q = (p * 3 + k / 4) % 1
            x = cx - 10 + k * 7
            y = cy + 6 + q * 14
            d.line((x, y, x - 1, y + 3), fill=WATER + (round(255 * e * (1 - q)),), width=1)
    f.over(fx)
    return f


def st_angry(i, p, e):
    f = Frame()
    jx = random.Random(i).choice((-1, 0, 1)) * e
    f.shadow()
    f.sprite(pose("angry"), cx=75 + jx, sy=breathe(p, 0.02, cycles=4))

    def fx(d, im):
        for k, side in enumerate((-1, 1)):
            q = (p * 2 + k * 0.5) % 1
            if q > 0.75:
                continue
            x = 75 + side * (24 + q * 10)
            y = 36 - q * 20
            stamp(d, "puff" if q < 0.4 else "puff_s", x, y, (236, 240, 248), e)
        if (i // 3) % 2 == 0:
            stamp(d, "vein", 103, 38, RED, e)
    f.over(fx)
    return f


def st_error(i, p, e):
    f = Frame()
    shock = (p % 0.5) < 0.08
    f.shadow()
    if p > 0.1:
        f.sprite(pose("sad"), cx=75 + (1 if shock and i % 2 else 0))
    else:
        f.sprite(pose("sit", "look_u"))

    def fx(d, im):
        on = (i // 2) % 3 != 0
        cx, cy = 110, 26
        al = round(255 * (1 if on else 0.45))
        d.polygon(((cx, cy - 11), (cx + 12, cy + 9), (cx - 12, cy + 9)), fill=(255, 196, 40, al), outline=OUTLINE + (al,))
        d.rectangle((cx - 1, cy - 4, cx + 1, cy + 3), fill=OUTLINE + (al,))
        d.rectangle((cx - 1, cy + 5, cx + 1, cy + 6), fill=OUTLINE + (al,))
        rnd = random.Random(i // 2)
        for _ in range(3 if on else 1):
            x, y = rnd.uniform(24, 126), rnd.uniform(30, 90)
            if abs(x - 75) < 28:
                x += 32 if x > 75 else -32
            d.line([(x, y), (x + 3, y + 3), (x + 1, y + 4), (x + 4, y + 8)], fill=YELLOW + (255,), width=1)
    f.over(fx)
    return f


def st_canceled(i, p, e):
    f = Frame()
    f.shadow(cx=68)
    if p < 0.3:
        f.sprite(pose("sit", "look_r" if p > 0.1 else ""), cx=68)
    elif p < 0.45:
        f.sprite(pose("ask"), cx=68)
    else:
        f.sprite(pose("sit", "blink" if p < 0.8 else ""), cx=68)

    def mug(d, im):
        bx, by = 108, 108
        if p < 0.45:
            a = min(1.0, p / 0.08 + 0.15)
            stamp(d, "mug", bx, by, WHITE, a)
            d.line((bx - 3, by - 1, bx + 1, by - 1), fill=CYAN + (round(255 * a),))
            for k in range(2):
                q = (p * 4 + k / 2) % 1
                px(d, bx - 2 + k * 3, by - 7 - q * 8, (200, 210, 230), (1 - q) * 0.7 * a)
        else:
            q = (p - 0.45) / 0.55
            x = bx + q * 60
            y = by + max(0.0, q - 0.2) ** 2 * 140 - math.sin(min(1.0, q * 4) * math.pi) * 6
            img = Image.new("RGBA", (14, 14), (0, 0, 0, 0))
            stamp(ImageDraw.Draw(img), "mug", 7, 7, WHITE)
            img = img.rotate(-q * 540, resample=Image.NEAREST)
            im.alpha_composite(img, (round(x - 7), round(y - 7)))
            if q < 0.4:
                for k in range(4):
                    px(d, bx + 4 + k * 3, by + 3 - k % 2, (150, 110, 70), 1 - q * 2.5)
    f.over(mug)
    return f


def st_tired(i, p, e):
    f = Frame()
    f.shadow(rx=24)
    f.sprite(pose("tired"), sy=breathe(p, 0.02))

    def fx(d, im):
        q = (p * 1.5) % 1
        stamp(d, "drop", 106, 42 + q * 10, WATER, (1 - q) * min(1.0, q * 6))
        bx, by = 20, 18
        d.rectangle((bx, by, bx + 16, by + 8), outline=WHITE + (230,), fill=OUTLINE + (160,))
        d.rectangle((bx + 17, by + 2, bx + 18, by + 6), fill=WHITE + (230,))
        if (i // 4) % 2 == 0:
            d.rectangle((bx + 2, by + 2, bx + 4, by + 6), fill=RED + (255,))
    f.over(fx)
    return f


def st_closed(i, p, e):
    f = Frame()
    f.shadow(rx=24)
    f.sprite(pose("sleep"), sy=breathe(p, 0.022), sx=breathe(p + 0.5, 0.008))

    def zz(d, im):
        for k in range(3):
            q = (p + k / 3) % 1
            stamp(d, "z", 102 + q * 16 + 2 * math.sin(TAU * q), 46 - q * 34, LAVENDER, min(1.0, (1 - q) * 2, q * 5))
    f.over(zz)
    return f


STATES: Dict[str, Callable[[int, float, float], Frame]] = {name: globals()[f"st_{name}"] for name in SPEC}


def render_state(name: str) -> List[Image.Image]:
    n, (lo, hi), _ = SPEC[name]
    L = hi - lo + 1
    frames = []
    for i in range(n):
        if i < lo:
            e = smooth((i + 1) / (lo + 1))
        elif i > hi:
            e = smooth((n - 1 - i) / (n - hi))
        else:
            e = 1.0
        p = ((i - lo) % L) / L
        frames.append(STATES[name](i, p, e).render())
    return frames


def save_sheet(name: str, frames: List[Image.Image], out_dir: Path) -> None:
    n, loop, ms = SPEC[name]
    rows = -(-len(frames) // COLS)
    sheet = Image.new("RGBA", (FW * COLS, FH * rows), (0, 0, 0, 0))
    for k, fr in enumerate(frames):
        sheet.paste(fr, ((k % COLS) * FW, (k // COLS) * FH))
    out_dir.mkdir(parents=True, exist_ok=True)
    webp = out_dir / f"{name}.webp"
    sheet.save(webp, "WEBP", lossless=True, method=6, exact=False)
    meta = {"w": FW, "h": FH, "cols": COLS, "durations": [ms] * n, "loop": [loop[0], loop[1]]}
    (out_dir / f"{name}.json").write_text(json.dumps(meta) + "\n")
    print(f"assets/{out_dir.name}/{name}.webp: {n} frames, loop {loop[0]}..{loop[1]}, {webp.stat().st_size // 1024} KB")


def contact_sheet(all_frames: Dict[str, List[Image.Image]], path: Path, bg: Color = (24, 27, 40)) -> None:
    names = list(all_frames)
    cols = 5
    rows = -(-len(names) // cols)
    scale = 2
    tile = (FW * scale, FH * scale)
    img = Image.new("RGB", (tile[0] * cols, (tile[1] + 14) * rows), bg)
    d = ImageDraw.Draw(img)
    for k, nm in enumerate(names):
        frs = all_frames[nm]
        lo, hi = SPEC[nm][1]
        fr = frs[(lo + hi) // 2 if nm not in ("canceled", "delegating") else lo + (hi - lo) // 3]
        x, y = (k % cols) * tile[0], (k // cols) * (tile[1] + 14)
        big = fr.resize(tile, Image.NEAREST)
        img.paste(big, (x, y), big)
        d.text((x + 6, y + tile[1]), nm, fill=(200, 220, 255))
    img.save(path)


def animated_preview(all_frames: Dict[str, List[Image.Image]], path: Path, bg: Color = (24, 27, 40)) -> None:
    """Every state's loop, one after another, as an animated GIF/WebP for eyeballing."""
    out: List[Image.Image] = []
    durs: List[int] = []
    for nm, frs in all_frames.items():
        _, (lo, hi), ms = SPEC[nm]
        for _ in range(2 if hi - lo < 35 else 1):
            for fr in frs[lo:hi + 1]:
                base = Image.new("RGBA", (FW * 2, FH * 2), bg + (255,))
                base.alpha_composite(fr.resize((FW * 2, FH * 2), Image.NEAREST))
                ImageDraw.Draw(base).text((6, 4), nm, fill=(200, 220, 255))
                out.append(base.convert("RGB"))
                durs.append(ms)
    out[0].save(path, save_all=True, append_images=out[1:], duration=durs, loop=0)


def main(argv: Optional[Sequence[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="Render the Cozy Hoodie Cat skin (assets/neon-cat).")
    ap.add_argument("states", nargs="*", help="States to rebuild (default: all 19)")
    ap.add_argument("--out", type=Path, default=OUT_DIR)
    ap.add_argument("--preview", type=Path, help="Write a contact-sheet PNG here")
    ap.add_argument("--anim", type=Path, help="Write an animated preview (.gif/.webp) here")
    args = ap.parse_args(argv)
    targets = args.states or list(SPEC)
    for t in targets:
        if t not in SPEC:
            raise SystemExit(f"Unknown state: {t}")
    rendered: Dict[str, List[Image.Image]] = {}
    for name in targets:
        frames = render_state(name)
        save_sheet(name, frames, args.out)
        rendered[name] = frames
    (args.out / "skin.json").write_text(json.dumps(SKIN_META, indent=2) + "\n")
    if args.preview:
        contact_sheet(rendered, args.preview)
        print(f"preview: {args.preview}")
    if args.anim:
        animated_preview(rendered, args.anim)
        print(f"animation: {args.anim}")


if __name__ == "__main__":
    sys.exit(main())
