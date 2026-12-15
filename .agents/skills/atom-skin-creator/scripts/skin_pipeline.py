#!/usr/bin/env python3
"""End-to-end skin lifecycle pipeline (everything before and after PNG creation).

Automates scaffolding before PNGs are drawn (`init`), generating moving animated
previews (`preview` -> interactive `preview.html` + animated `preview.gif`),
packing PNGs into lossless WebP + JSON (`build`), validating local or upstream PR
readiness (`check`), running CI (`verify`), and cleaning staging files (`clean`).

Subcommands:
  init     Scaffold isolated PNG workspace, manifest.json, and state folders.
  preview  Render live moving animations (`preview.html` + `preview.gif`) for review.
  build    Pack PNG frames (or sheets/*.png) into assets/<skin>/ WebP + JSON.
  check    Validate assets/<skin>/ (add --pr for upstream contribution checks).
  verify   Run the full Atom CI verification suite.
  clean    Remove temporary PNG staging files before committing.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import webbrowser
import zlib
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import validate_skin as VS  # noqa: E402

ROOT = SCRIPT_DIR.parents[3]
ALL_STATES = VS.STATES
SKIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
RESERVED_IDS = frozenset({"variants", "all", "default"})
DEFAULT_WORK_ROOT = ".atom-skin-work"

_FONT_3X5: dict[str, tuple[int, int, int, int, int]] = {
    "A": (2, 5, 7, 5, 5), "B": (6, 5, 6, 5, 6), "C": (3, 4, 4, 4, 3),
    "D": (6, 5, 5, 5, 6), "E": (7, 4, 6, 4, 7), "F": (7, 4, 6, 4, 4),
    "G": (3, 4, 5, 5, 3), "H": (5, 5, 7, 5, 5), "I": (7, 2, 2, 2, 7),
    "J": (1, 1, 1, 5, 2), "K": (5, 5, 6, 5, 5), "L": (4, 4, 4, 4, 7),
    "M": (5, 7, 5, 5, 5), "N": (5, 7, 7, 5, 5), "O": (2, 5, 5, 5, 2),
    "P": (6, 5, 6, 4, 4), "Q": (2, 5, 5, 3, 1), "R": (6, 5, 6, 5, 5),
    "S": (3, 4, 2, 1, 6), "T": (7, 2, 2, 2, 2), "U": (5, 5, 5, 5, 7),
    "V": (5, 5, 5, 5, 2), "W": (5, 5, 5, 7, 5), "X": (5, 5, 2, 5, 5),
    "Y": (5, 5, 2, 2, 2), "Z": (7, 1, 2, 4, 7),
    "0": (7, 5, 5, 5, 7), "1": (2, 6, 2, 2, 7), "2": (7, 1, 7, 4, 7),
    "3": (7, 1, 7, 1, 7), "4": (5, 5, 7, 1, 1), "5": (7, 4, 7, 1, 7),
    "6": (7, 4, 7, 5, 7), "7": (7, 1, 2, 2, 2), "8": (7, 5, 7, 5, 7),
    "9": (7, 5, 7, 1, 7), "-": (0, 0, 7, 0, 0), "_": (0, 0, 0, 0, 7),
    " ": (0, 0, 0, 0, 0),
}


def _nat_key(p: Path) -> list[object]:
    """Natural sort key so 1.png, 2.png, ..., 10.png sort numerically."""
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", p.stem)]


# ---------------------------------------------------------------------------
# Stdlib PNG codec (supports non-interlaced 8-bit L, RGB, Indexed P, LA, RGBA)
# ---------------------------------------------------------------------------

def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)


def _read_png_rgba_stdlib(path: Path) -> tuple[int, int, bytearray]:
    """Decode non-interlaced 8-bit PNG (L/RGB/P/LA/RGBA) to raw RGBA bytes."""
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{path}: not a PNG file")
    pos = 8
    w = h = bit_depth = color_type = interlace = 0
    idat = bytearray()
    plte = b""
    trns = b""
    while pos + 8 <= len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        ctype = data[pos + 4 : pos + 8]
        chunk = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            w, h, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", chunk)
        elif ctype == b"PLTE":
            plte = chunk
        elif ctype == b"tRNS":
            trns = chunk
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    if w <= 0 or h <= 0 or bit_depth != 8 or interlace != 0 or color_type not in (0, 2, 3, 4, 6):
        raise ValueError(
            f"{path}: PNG format ({w}x{h}, depth={bit_depth}, color={color_type}, interlace={interlace}) requires Pillow"
        )
    if color_type == 3 and not plte:
        raise ValueError(f"{path}: indexed PNG missing PLTE chunk")
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    raw = zlib.decompress(bytes(idat))
    stride = w * bpp
    if len(raw) < h * (stride + 1):
        raise ValueError(f"{path}: truncated IDAT stream ({len(raw)} < {h * (stride + 1)} bytes)")
    recon = bytearray(h * stride)
    in_pos = 0
    for y in range(h):
        ftype = raw[in_pos]
        in_pos += 1
        row_start = y * stride
        prev_start = (y - 1) * stride
        for x in range(stride):
            val = raw[in_pos + x]
            a = recon[row_start + x - bpp] if x >= bpp else 0
            b = recon[prev_start + x] if y > 0 else 0
            c = recon[prev_start + x - bpp] if (y > 0 and x >= bpp) else 0
            if ftype == 0:
                out = val
            elif ftype == 1:
                out = (val + a) & 0xFF
            elif ftype == 2:
                out = (val + b) & 0xFF
            elif ftype == 3:
                out = (val + ((a + b) >> 1)) & 0xFF
            elif ftype == 4:
                out = (val + _paeth(a, b, c)) & 0xFF
            else:
                raise ValueError(f"{path}: unknown PNG filter {ftype}")
            recon[row_start + x] = out
        in_pos += stride

    if color_type == 6:
        return w, h, recon
    rgba = bytearray(w * h * 4)
    if color_type == 2:
        tr = struct.unpack(">HHH", trns[:6]) if len(trns) >= 6 else None
        for i in range(w * h):
            r, g, b = recon[i * 3 : i * 3 + 3]
            a = 0 if (tr and (r, g, b) == tr) else 255
            rgba[i * 4 : i * 4 + 4] = bytes((r, g, b, a))
    elif color_type == 0:
        tg = struct.unpack(">H", trns[:2])[0] if len(trns) >= 2 else None
        for i in range(w * h):
            g = recon[i]
            a = 0 if (tg is not None and g == tg) else 255
            rgba[i * 4 : i * 4 + 4] = bytes((g, g, g, a))
    elif color_type == 3:
        n_pal = len(plte) // 3
        for i in range(w * h):
            idx = recon[i]
            if idx >= n_pal:
                raise ValueError(f"{path}: palette index {idx} out of range")
            r, g, b = plte[idx * 3 : idx * 3 + 3]
            a = trns[idx] if idx < len(trns) else 255
            rgba[i * 4 : i * 4 + 4] = bytes((r, g, b, a))
    else:
        for i in range(w * h):
            g, a = recon[i * 2], recon[i * 2 + 1]
            rgba[i * 4 : i * 4 + 4] = bytes((g, g, g, a))
    return w, h, rgba


def _encode_png_rgba_bytes(w: int, h: int, rgba: bytes | bytearray) -> bytes:
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    rows = bytearray()
    stride = w * 4
    for y in range(h):
        rows.append(0)
        rows.extend(rgba[y * stride : (y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b"")


def _encode_webp_external(png_path: Path, webp_path: Path) -> bool:
    if shutil.which("ffmpeg"):
        res = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(png_path), "-c:v", "libwebp", "-lossless", "1", "-compression_level", "6", str(webp_path)],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and webp_path.is_file():
            return True
    if shutil.which("cwebp"):
        res = subprocess.run(
            ["cwebp", "-quiet", "-lossless", "-z", "9", str(png_path), "-o", str(webp_path)],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and webp_path.is_file():
            return True
    return False


def _alpha_stats_rgba(rgba: bytes | bytearray) -> tuple[bool, bool]:
    """Return (has_non_empty, has_transparency) for an RGBA buffer."""
    alphas = memoryview(rgba)[3::4]
    return any(a > 0 for a in alphas), any(a < 255 for a in alphas)


def _load_state_rgba_tiles(
    st: str,
    vr: Path,
    fw: int,
    fh: int,
    default_cols: int,
    st_cfg: dict,
    resize_mode: str,
) -> tuple[list[bytearray], dict] | None:
    """Load all tiles for one state as RGBA bytearrays + validated metadata."""
    frames_dir = vr / "frames" / st
    sheet_png = vr / "sheets" / f"{st}.png"
    override_path = frames_dir / "state.json"
    override: dict = {}
    if override_path.is_file():
        try:
            override = json.loads(override_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SystemExit(f"{override_path}: invalid JSON ({exc})") from exc
        if not isinstance(override, dict):
            raise SystemExit(f"{override_path}: root must be a JSON object")

    pngs = sorted(frames_dir.glob("*.png"), key=_nat_key) if frames_dir.is_dir() else []
    has_sheet = sheet_png.is_file()
    if not pngs and not has_sheet:
        return None
    if pngs and has_sheet:
        raise SystemExit(f"{st}: found both {frames_dir}/*.png and {sheet_png}; keep only one source")

    tw = int(override.get("w", fw))
    th = int(override.get("h", fh))
    if tw <= 0 or th <= 0:
        raise SystemExit(f"{st}: invalid frame size {tw}x{th}")

    if "fps" in override:
        fps_val = float(override["fps"])
        if fps_val <= 0:
            raise SystemExit(f"{st}: invalid fps={fps_val!r}; must be > 0")
        default_dur = max(10, round(1000.0 / fps_val))
    else:
        default_dur = int(override.get("duration_ms", st_cfg.get("duration_ms", 100)))
        if default_dur <= 0:
            raise SystemExit(f"{st}: invalid duration_ms={default_dur!r}; must be > 0")
    cols_pref = int(override.get("cols", st_cfg.get("cols", default_cols)))
    if cols_pref <= 0:
        raise SystemExit(f"{st}: invalid cols={cols_pref}")

    try:
        from PIL import Image  # type: ignore
    except ImportError:
        Image = None

    tiles: list[bytearray] = []
    if Image is not None:
        resampler = Image.Resampling.NEAREST if resize_mode == "nearest" else Image.Resampling.LANCZOS
        if pngs:
            for p in pngs:
                with Image.open(p) as im:
                    rgba = im.convert("RGBA")
                    if rgba.size != (tw, th):
                        if resize_mode == "none":
                            raise SystemExit(f"{p}: size {rgba.size[0]}x{rgba.size[1]} != {tw}x{th} (pass --resize nearest|lanczos)")
                        rgba = rgba.resize((tw, th), resampler)
                    tiles.append(bytearray(rgba.tobytes()))
        else:
            with Image.open(sheet_png) as im:
                rgba = im.convert("RGBA")
                sw, sh = rgba.size
                if sw % tw != 0 or sh % th != 0:
                    raise SystemExit(f"{sheet_png}: size {sw}x{sh} is not divisible by {tw}x{th}")
                scols, srows = sw // tw, sh // th
                cols_pref = scols
                for r in range(srows):
                    for c in range(scols):
                        tile = rgba.crop((c * tw, r * th, (c + 1) * tw, (r + 1) * th))
                        tiles.append(bytearray(tile.tobytes()))
    else:
        if resize_mode != "none":
            raise SystemExit("--resize requires Pillow (run via `uv run --with pillow ...`)")
        try:
            if pngs:
                for p in pngs:
                    pw, ph, rgba = _read_png_rgba_stdlib(p)
                    if (pw, ph) != (tw, th):
                        raise SystemExit(f"{p}: size {pw}x{ph} != {tw}x{th} (use Pillow for --resize)")
                    tiles.append(rgba)
            else:
                sw, sh, sheet_rgba = _read_png_rgba_stdlib(sheet_png)
                if sw % tw != 0 or sh % th != 0:
                    raise SystemExit(f"{sheet_png}: size {sw}x{sh} is not divisible by {tw}x{th}")
                scols, srows = sw // tw, sh // th
                cols_pref = scols
                for r in range(srows):
                    for c in range(scols):
                        tile = bytearray(tw * th * 4)
                        ox, oy = c * tw, r * th
                        for y in range(th):
                            s_off = ((oy + y) * sw + ox) * 4
                            tile[y * tw * 4 : (y + 1) * tw * 4] = sheet_rgba[s_off : s_off + tw * 4]
                        tiles.append(tile)
        except (ValueError, zlib.error, OSError) as exc:
            raise SystemExit(str(exc)) from exc

    if has_sheet:
        while len(tiles) > 1 and not _alpha_stats_rgba(tiles[-1])[0]:
            tiles.pop()

    if not tiles:
        raise SystemExit(f"{st}: 0 frames found")

    blank_count = 0
    opaque_count = 0
    for t in tiles:
        has_non_empty, has_trans = _alpha_stats_rgba(t)
        if not has_non_empty:
            blank_count += 1
        if not has_trans:
            opaque_count += 1
    if blank_count == len(tiles):
        raise SystemExit(f"{st}: all {len(tiles)} frames are completely transparent/empty")
    if blank_count:
        print(f"WARN:  {st}: {blank_count}/{len(tiles)} frame(s) are completely empty")
    if opaque_count == len(tiles):
        print(f"WARN:  {st}: frames have no transparent background pixels (alpha=255 everywhere)")

    n = len(tiles)
    cols = min(cols_pref, n)
    if "durations" in override:
        durations = [int(d) for d in override["durations"]]
        if len(durations) != n or not all(d > 0 for d in durations):
            raise SystemExit(f"{override_path}: durations must have {n} positive ints")
    else:
        durations = [default_dur] * n

    loop_spec = override.get("loop", st_cfg.get("loop", "full"))
    if loop_spec == "full" or loop_spec is None:
        loop = [0, n - 1]
    elif isinstance(loop_spec, list) and len(loop_spec) == 2:
        loop = [int(loop_spec[0]), int(loop_spec[1])]
    else:
        raise SystemExit(f"{st}: invalid loop spec {loop_spec!r}")
    if not (0 <= loop[0] <= loop[1] < n):
        raise SystemExit(f"{st}: loop={loop} out of bounds for {n} frame(s)")

    meta = {"w": tw, "h": th, "cols": cols, "durations": durations, "loop": loop}
    return tiles, meta


def _pack_tiles_rgba(tiles: list[bytearray], fw: int, fh: int, cols: int) -> tuple[int, int, bytearray]:
    n = len(tiles)
    rows = -(-n // cols)
    sw, sh = fw * cols, fh * rows
    buf = bytearray(sw * sh * 4)
    for idx, tile_bytes in enumerate(tiles):
        ox, oy = (idx % cols) * fw, (idx // cols) * fh
        for y in range(fh):
            dst_off = ((oy + y) * sw + ox) * 4
            src_off = y * fw * 4
            buf[dst_off : dst_off + fw * 4] = tile_bytes[src_off : src_off + fw * 4]
    return sw, sh, buf


# ---------------------------------------------------------------------------
# Subcommand: init
# ---------------------------------------------------------------------------

def _parse_size(spec: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d+)[xX](\d+)", spec.strip())
    if not m:
        raise SystemExit(f"Invalid --size {spec!r}; expected WxH like 150x120")
    w, h = int(m.group(1)), int(m.group(2))
    if w <= 0 or h <= 0:
        raise SystemExit("--size dimensions must be positive")
    return w, h


def cmd_init(args: argparse.Namespace) -> int:
    skin_id = args.skin_id.strip()
    if not SKIN_ID_RE.fullmatch(skin_id) or skin_id in RESERVED_IDS:
        raise SystemExit(f"Invalid skin id {skin_id!r}; use lowercase a-z, 0-9, '-' or '_'")

    out_assets = Path(args.assets_dir) / skin_id
    if out_assets.exists() and not args.force:
        raise SystemExit(f"assets/{skin_id} already exists (pass --force to scaffold a workspace anyway)")

    w, h = _parse_size(args.size)
    if args.cols <= 0:
        raise SystemExit("--cols must be positive")
    if args.fps is not None:
        if args.fps <= 0:
            raise SystemExit("--fps must be positive")
        base_dur = max(10, round(1000.0 / args.fps))
    else:
        if args.duration_ms <= 0:
            raise SystemExit("--duration-ms must be positive")
        base_dur = args.duration_ms

    if args.states.lower() == "all":
        states = list(ALL_STATES)
    else:
        states: list[str] = []
        for s in (x.strip() for x in args.states.split(",") if x.strip()):
            if s not in ALL_STATES:
                raise SystemExit(f"Unknown state {s!r}")
            if s not in states:
                states.append(s)
        if "idle" not in states:
            states.insert(0, "idle")

    variants: list[str] = []
    if args.variants:
        for v in (x.strip() for x in args.variants.split(",") if x.strip()):
            if not SKIN_ID_RE.fullmatch(v) or v in RESERVED_IDS:
                raise SystemExit(f"Invalid variant name {v!r}")
            if v not in variants:
                variants.append(v)

    work_dir = Path(args.work_dir) / skin_id
    if work_dir.exists() and not args.force:
        raise SystemExit(f"Workspace {work_dir} already exists (pass --force to update/reuse)")
    work_dir.mkdir(parents=True, exist_ok=True)

    state_cfg: dict[str, dict] = {}
    for st in states:
        dur = 65 if (st == "dance" and base_dur == 100 and args.fps is None) else base_dur
        state_cfg[st] = {"duration_ms": dur, "cols": args.cols, "loop": "full"}

    default_name = skin_id.replace("-", " ").replace("_", " ").title()
    if not VS.HEX_RE.fullmatch(args.accent):
        raise SystemExit(f"Invalid --accent hex {args.accent!r}")

    manifest: dict = {
        "id": skin_id,
        "name": args.name or default_name,
        "tagline": args.tagline or "Custom Atom companion",
        "accent": args.accent,
        "order": args.order,
        "frame_size": [w, h],
        "cols": args.cols,
        "states": state_cfg,
    }
    if variants:
        manifest["variants"] = variants
        manifest["defaultVariant"] = variants[0]

    (work_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    variant_roots = (
        [work_dir if v == variants[0] else (work_dir / "variants" / v) for v in variants]
        if variants
        else [work_dir]
    )
    for vr in variant_roots:
        (vr / "sheets").mkdir(parents=True, exist_ok=True)
        for st in states:
            (vr / "frames" / st).mkdir(parents=True, exist_ok=True)

    guide = (
        f"Atom Skin Workspace: {skin_id} ({w}x{h})\n"
        f"{'=' * 50}\n\n"
        "Supply PNG artwork using EITHER method per state:\n"
        "  1. Per-frame transparent PNGs: frames/<state>/000.png, 001.png, ...\n"
        "     Optional override: frames/<state>/state.json\n"
        '       e.g. {"durations": [100, 100, ...], "loop": [5, 34]}\n'
        "  2. Pre-packed transparent PNG grid: sheets/<state>.png\n\n"
        "Iteration loop (PNGs only — fast, zero PR overhead):\n"
        f"  python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py preview {work_dir} --open\n"
        f"  python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py preview {work_dir} --states dance,angry\n\n"
        "Finalize & PR prep (run ONCE when animations are final):\n"
        f"  python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py build {work_dir} --clean-out\n"
        f"  python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py check assets/{skin_id} --pr\n"
        f"  python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py clean {work_dir}\n"
        "  python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py verify\n"
    )
    (work_dir / "HOW_TO_FILL.txt").write_text(guide, encoding="utf-8")
    print(f"OK: initialized skin workspace at {work_dir} ({len(states)} state folders)")
    return 0


# ---------------------------------------------------------------------------
# Subcommand: preview (live moving preview.html + animated preview.gif)
# ---------------------------------------------------------------------------

def _draw_text(buf: bytearray, bw: int, bh: int, x: int, y: int, text: str, rgb: tuple[int, int, int], scale: int = 2) -> None:
    r, g, b = rgb
    cx = x
    for ch in text.upper():
        rows = _FONT_3X5.get(ch, _FONT_3X5[" "])
        for ry, bits in enumerate(rows):
            for rx in range(3):
                if (bits >> (2 - rx)) & 1:
                    for dy in range(scale):
                        for dx in range(scale):
                            px, py = cx + rx * scale + dx, y + ry * scale + dy
                            if 0 <= px < bw and 0 <= py < bh:
                                o = (py * bw + px) * 4
                                buf[o], buf[o + 1], buf[o + 2], buf[o + 3] = r, g, b, 255
        cx += 4 * scale


def _fill_rect(buf: bytearray, bw: int, bh: int, x0: int, y0: int, w: int, h: int, rgba: tuple[int, int, int, int]) -> None:
    r, g, b, a = rgba
    for py in range(max(0, y0), min(bh, y0 + h)):
        for px in range(max(0, x0), min(bw, x0 + w)):
            o = (py * bw + px) * 4
            buf[o], buf[o + 1], buf[o + 2], buf[o + 3] = r, g, b, a


def _blit_alpha(dst: bytearray, dw: int, dh: int, dx: int, dy: int, src: bytearray, sw: int, sh: int) -> None:
    for y in range(sh):
        py = dy + y
        if py < 0 or py >= dh:
            continue
        for x in range(sw):
            px = dx + x
            if px < 0 or px >= dw:
                continue
            so = (y * sw + x) * 4
            sa = src[so + 3]
            if sa == 0:
                continue
            do = (py * dw + px) * 4
            if sa == 255:
                dst[do : do + 4] = src[so : so + 4]
            else:
                inv = 255 - sa
                dst[do] = (src[so] * sa + dst[do] * inv) // 255
                dst[do + 1] = (src[so + 1] * sa + dst[do + 1] * inv) // 255
                dst[do + 2] = (src[so + 2] * sa + dst[do + 2] * inv) // 255
                dst[do + 3] = 255


def _write_gif_stdlib(path: Path, w: int, h: int, frames_rgba: list[bytearray], delays_ms: list[int]) -> None:
    """Write a looping GIF89a using a 6x6x6 + UI palette and uncompressed 9-bit LZW."""
    palette: list[tuple[int, int, int]] = []
    for r in (0, 51, 102, 153, 204, 255):
        for g in (0, 51, 102, 153, 204, 255):
            for b in (0, 51, 102, 153, 204, 255):
                palette.append((r, g, b))
    # Fill remaining 40 slots with Atom UI darks/highlights & grayscale ramp
    extras = [(15, 22, 48), (24, 34, 68), (62, 86, 138), (226, 232, 240)]
    for i in range(36):
        v = round(i * 255 / 35)
        extras.append((v, v, v))
    palette.extend(extras)
    pal_bytes = bytes(c for rgb in palette for c in rgb)

    # Exact lookup cache for speed
    ui_map = {rgb: 216 + idx for idx, rgb in enumerate(extras[:4])}
    q_cache: dict[tuple[int, int, int], int] = dict(ui_map)

    def quantize_frame(rgba: bytearray) -> bytes:
        out = bytearray(w * h)
        for i in range(w * h):
            o = i * 4
            key = (rgba[o], rgba[o + 1], rgba[o + 2])
            idx = q_cache.get(key)
            if idx is None:
                r, g, b = key
                if max(r, g, b) - min(r, g, b) <= 12:
                    idx = 220 + round(((r + g + b) / 3.0) * 35.0 / 255.0)
                else:
                    idx = ((r + 25) // 51) * 36 + ((g + 25) // 51) * 6 + ((b + 25) // 51)
                q_cache[key] = idx
            out[i] = idx
        return bytes(out)

    def pack_lzw9(indices: bytes) -> bytes:
        # Uncompressed 9-bit LZW (min_code_size=8): emit clear_code=256 every 240 bytes
        bits = 0
        nbits = 0
        raw_stream = bytearray()

        def emit(code: int) -> None:
            nonlocal bits, nbits
            bits |= (code & 0x1FF) << nbits
            nbits += 9
            while nbits >= 8:
                raw_stream.append(bits & 0xFF)
                bits >>= 8
                nbits -= 8

        emit(256)
        count = 0
        for px in indices:
            emit(px)
            count += 1
            if count >= 240:
                emit(256)
                count = 0
        emit(257)
        if nbits > 0:
            raw_stream.append(bits & 0xFF)

        sub = bytearray([8])  # min code size
        for i in range(0, len(raw_stream), 255):
            chunk = raw_stream[i : i + 255]
            sub.append(len(chunk))
            sub.extend(chunk)
        sub.append(0)
        return bytes(sub)

    out = bytearray()
    out.extend(b"GIF89a")
    out.extend(struct.pack("<HHBBB", w, h, 0xF7, 0, 0))  # global 256-color table
    out.extend(pal_bytes)
    # Netscape infinite loop extension
    out.extend(b"\x21\xFF\x0BNETSCAPE2.0\x03\x01\x00\x00\x00")
    for rgba, d_ms in zip(frames_rgba, delays_ms):
        delay_cs = min(65535, max(2, round(d_ms / 10)))
        out.extend(struct.pack("<BBBHB", 0x21, 0xF9, 4, delay_cs, 0))
        out.append(0)  # no transparent index (already composited on card/page)
        out.extend(struct.pack("<BHHHHB", 0x2C, 0, 0, w, h, 0))
        out.extend(pack_lzw9(quantize_frame(rgba)))
    out.append(0x3B)
    path.write_bytes(bytes(out))


def _save_gif(path: Path, w: int, h: int, frames_rgba: list[bytearray], delays_ms: list[int]) -> None:
    try:
        from PIL import Image  # type: ignore
    except ImportError:
        Image = None

    if Image is not None:
        pil_frames = [
            Image.frombytes("RGBA", (w, h), bytes(fr)).convert("RGB").quantize(
                colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE
            )
            for fr in frames_rgba
        ]
        clamped = [max(20, d) for d in delays_ms]
        if len(pil_frames) == 1:
            pil_frames[0].save(path, loop=0, optimize=True)
        else:
            pil_frames[0].save(
                path,
                save_all=True,
                append_images=pil_frames[1:],
                duration=clamped,
                loop=0,
                optimize=True,
                disposal=1,
            )
    else:
        _write_gif_stdlib(path, w, h, frames_rgba, delays_ms)


def _frame_at_ms(durations: list[int], t_ms: int) -> int:
    total = sum(durations)
    if total <= 0 or len(durations) <= 1:
        return 0
    rem = t_ms % total
    acc = 0
    for i, d in enumerate(durations):
        acc += d
        if rem < acc:
            return i
    return len(durations) - 1


def _build_preview_gif(
    loaded: list[tuple[str, list[bytearray], dict]],
    out_path: Path,
) -> tuple[int, int, int]:
    """Build a single moving animated GIF grid playing every state at real timing."""
    pad = 10
    hdr_h = 20
    bg_page = (15, 22, 48, 255)
    bg_card = (24, 34, 68, 255)
    border = (62, 86, 138, 255)
    txt_col = (226, 232, 240)

    grid_cols = min(5, len(loaded))
    grid_rows = -(-len(loaded) // grid_cols)
    cell_w = max(m["w"] for _, _, m in loaded)
    cell_h = max(m["h"] for _, _, m in loaded)
    card_w = cell_w + 12
    card_h = hdr_h + cell_h + 6
    out_w = pad + grid_cols * (card_w + pad)
    out_h = pad + grid_rows * (card_h + pad)

    base = bytearray(bg_page * (out_w * out_h))
    slots: list[tuple[int, int, list[bytearray], dict]] = []
    for idx, (st, tiles, meta) in enumerate(loaded):
        gc, gr = idx % grid_cols, idx // grid_cols
        cx0 = pad + gc * (card_w + pad)
        cy0 = pad + gr * (card_h + pad)
        _fill_rect(base, out_w, out_h, cx0 - 1, cy0 - 1, card_w + 2, card_h + 2, border)
        _fill_rect(base, out_w, out_h, cx0, cy0, card_w, card_h, bg_card)
        _draw_text(base, out_w, out_h, cx0 + 6, cy0 + 5, st, txt_col, scale=2)
        slots.append((cx0 + 6 + (cell_w - meta["w"]) // 2, cy0 + hdr_h + (cell_h - meta["h"]) // 2, tiles, meta))

    all_durs = {d for _, _, m in loaded for d in m["durations"]}
    max_total_ms = max(sum(m["durations"]) for _, _, m in loaded)
    if len(all_durs) == 1:
        dt_ms = max(40, next(iter(all_durs)))
        n_ticks = min(120, max(1, max_total_ms // dt_ms))
    else:
        dt_ms = 50
        n_ticks = min(100, max(1, -(-max_total_ms // dt_ms)))

    frames_rgba: list[bytearray] = []
    for tick in range(n_ticks):
        t_ms = tick * dt_ms
        fr = bytearray(base)
        for fx, fy, tiles, meta in slots:
            fidx = _frame_at_ms(meta["durations"], t_ms)
            _blit_alpha(fr, out_w, out_h, fx, fy, tiles[fidx], meta["w"], meta["h"])
        frames_rgba.append(fr)

    _save_gif(out_path, out_w, out_h, frames_rgba, [dt_ms] * len(frames_rgba))
    return out_w, out_h, n_ticks


def _build_state_gif(st: str, tiles: list[bytearray], meta: dict, out_path: Path) -> None:
    """Build a compact single-state animated GIF on Atom's dark preview card."""
    pad = 8
    hdr_h = 20
    fw, fh = meta["w"], meta["h"]
    out_w, out_h = fw + pad * 2, hdr_h + fh + pad
    base = bytearray((15, 22, 48, 255) * (out_w * out_h))
    _fill_rect(base, out_w, out_h, pad - 1, hdr_h - 1, fw + 2, fh + 2, (62, 86, 138, 255))
    _fill_rect(base, out_w, out_h, pad, hdr_h, fw, fh, (24, 34, 68, 255))
    _draw_text(base, out_w, out_h, pad, 5, st, (226, 232, 240), scale=2)
    frames_rgba: list[bytearray] = []
    for tile in tiles:
        fr = bytearray(base)
        _blit_alpha(fr, out_w, out_h, pad, hdr_h, tile, fw, fh)
        frames_rgba.append(fr)
    _save_gif(out_path, out_w, out_h, frames_rgba, meta["durations"])


def _build_preview_html(
    manifest: dict,
    loaded: list[tuple[str, list[bytearray], dict]],
    out_path: Path,
) -> None:
    """Generate a zero-dependency interactive HTML animation player for all states."""
    payload: list[dict] = []
    for st, tiles, meta in loaded:
        sw, sh, sbuf = _pack_tiles_rgba(tiles, meta["w"], meta["h"], meta["cols"])
        b64 = base64.b64encode(_encode_png_rgba_bytes(sw, sh, sbuf)).decode("ascii")
        payload.append({
            "state": st,
            "w": meta["w"],
            "h": meta["h"],
            "cols": meta["cols"],
            "durations": meta["durations"],
            "loop": meta["loop"],
            "png": f"data:image/png;base64,{b64}",
        })

    title = html.escape(str(manifest.get("name") or manifest.get("id") or "Atom Skin"))
    tagline = html.escape(str(manifest.get("tagline") or ""))
    accent = str(manifest.get("accent") or "#38bdf8")
    if not VS.HEX_RE.fullmatch(accent):
        accent = "#38bdf8"

    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{title} — Atom Moving Animation Preview</title>
<style>
  :root {{ --accent: {accent}; --bg: #0b1022; --card: #141c38; --border: rgba(148,163,184,.2); --txt: #e2e8f0; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: system-ui, -apple-system, Segoe UI, sans-serif; background: var(--bg); color: var(--txt); padding: 18px; }}
  header {{ display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 16px; padding-bottom: 12px; border-bottom: 1px solid var(--border); }}
  h1 {{ margin: 0; font-size: 18px; color: #f8fafc; }}
  .sub {{ font-size: 12px; color: #94a3b8; margin-top: 2px; }}
  .controls {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
  button, select {{ background: var(--card); color: var(--txt); border: 1px solid var(--border); border-radius: 8px; padding: 6px 10px; font-size: 12px; cursor: pointer; }}
  button:hover {{ border-color: var(--accent); }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap: 12px; }}
  .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 10px; display: flex; flex-direction: column; align-items: center; cursor: pointer; transition: border-color .15s; }}
  .card:hover {{ border-color: var(--accent); }}
  .stage {{ display: grid; place-items: center; border-radius: 8px; padding: 6px; margin: 6px 0; }}
  .bg-dark .stage {{ background: #0f1630; }}
  .bg-light .stage {{ background: #f1f5f9; }}
  .bg-checker .stage {{ background: repeating-conic-gradient(#1e293b 0% 25%, #0f172a 0% 50%) 50% / 16px 16px; }}
  canvas {{ display: block; image-rendering: pixelated; }}
  .name {{ font-weight: 600; font-size: 13px; color: #f8fafc; }}
  .meta {{ font-size: 11px; color: #94a3b8; }}
  .modal {{ position: fixed; inset: 0; background: rgba(4,8,20,.8); display: none; place-items: center; z-index: 99; padding: 20px; }}
  .modal.open {{ display: grid; }}
  .modalBox {{ background: var(--card); border: 1px solid var(--accent); border-radius: 14px; padding: 18px; text-align: center; }}
</style>
</head>
<body class="bg-dark">
<header>
  <div><h1>{title} — Live Moving Preview ({len(payload)} states)</h1><div class="sub">{tagline} · Click any state to inspect zoomed</div></div>
  <div class="controls">
    <button id="playBtn">Pause</button>
    <label>Loop <select id="loopSel"><option value="full" selected>Full (intro+loop+outro)</option><option value="sustain">Sustain [lo..hi]</option></select></label>
    <label>Speed <select id="speedSel"><option value="0.5">0.5x</option><option value="1" selected>1x</option><option value="2">2x</option></select></label>
    <label>Mood <select id="moodSel"><option value="">Normal</option><option value="angry">Angry tint</option><option value="sad">Sad tint</option></select></label>
    <label>Bg <select id="bgSel"><option value="bg-dark">Dark</option><option value="bg-light">Light</option><option value="bg-checker">Checker</option></select></label>
    <label>Zoom <select id="zoomSel"><option value="1" selected>1x</option><option value="1.5">1.5x</option><option value="2">2x</option></select></label>
  </div>
</header>
<div class="grid" id="grid"></div>
<div class="modal" id="modal"><div class="modalBox"><div class="name" id="mTitle"></div><div class="stage"><canvas id="mCv"></canvas></div><div class="meta" id="mMeta"></div><div class="controls" style="justify-content:center;margin-top:8px"><button id="prevBtn">&lt; Prev</button><button id="nextBtn">Next &gt;</button><button id="closeBtn">Close</button></div></div></div>
<script>
const STATES = {json.dumps(payload).replace("<", "\\u003c")};
const MOOD_LOOK = {{ angry: {{ hue: 6, sat: 1.05, val: 0.98 }}, sad: {{ hue: 214, sat: 0.32, val: 0.78 }} }};
let playing = true, loopMode = "full", speed = 1, mood = "", zoom = 1, spot = null;

function recolourCanvas(img, moodName) {{
  const cv = document.createElement("canvas");
  cv.width = img.width; cv.height = img.height;
  const ctx = cv.getContext("2d");
  ctx.drawImage(img, 0, 0);
  const look = MOOD_LOOK[moodName];
  if (!look) return cv;
  const id = ctx.getImageData(0, 0, cv.width, cv.height), d = id.data;
  for (let i = 0; i < d.length; i += 4) {{
    if (!d[i+3]) continue;
    const r = d[i], g = d[i+1], b = d[i+2];
    const mx = Math.max(r,g,b), mn = Math.min(r,g,b), dl = mx - mn;
    let h = 0;
    if (dl) {{ h = mx===r ? ((g-b)/dl)%6 : mx===g ? (b-r)/dl+2 : (r-g)/dl+4; h *= 60; if (h<0) h+=360; }}
    let s = mx ? dl/mx : 0, v = mx/255;
    if (h >= 196 && h <= 226 && s > 0.35) {{
      h = look.hue; s = Math.max(0, Math.min(1, s * look.sat)); v = Math.max(0, Math.min(1, v * look.val));
      const ch = v*s, x = ch*(1-Math.abs(((h/60)%2)-1)), m = v-ch;
      const [rr,gg,bb] = h<60?[ch,x,0]:h<120?[x,ch,0]:h<180?[0,ch,x]:h<240?[0,x,ch]:h<300?[x,0,ch]:[ch,0,x];
      d[i]=(rr+m)*255; d[i+1]=(gg+m)*255; d[i+2]=(bb+m)*255;
    }}
  }}
  ctx.putImageData(id, 0, 0);
  return cv;
}}

const grid = document.getElementById("grid");
const items = STATES.map((s) => {{
  const card = document.createElement("div"); card.className = "card";
  const name = document.createElement("div"); name.className = "name"; name.textContent = s.state;
  const stage = document.createElement("div"); stage.className = "stage";
  const cv = document.createElement("canvas");
  const meta = document.createElement("div"); meta.className = "meta";
  meta.textContent = `${{s.durations.length}}f · loop [${{s.loop[0]}}..${{s.loop[1]}}]`;
  stage.appendChild(cv); card.append(name, stage, meta); grid.appendChild(card);
  const rec = {{ ...s, cv, ctx: cv.getContext("2d"), frame: 0, nextAt: 0, img: null, tinted: {{}} }};
  const im = new Image();
  im.onload = () => {{ rec.img = im; drawCard(rec); }};
  im.src = s.png;
  card.onclick = () => {{ spot = rec; document.getElementById("modal").classList.add("open"); drawSpot(); }};
  return rec;
}});

function sheetFor(rec) {{
  if (!rec.img) return null;
  if (!mood) return rec.img;
  return rec.tinted[mood] || (rec.tinted[mood] = recolourCanvas(rec.img, mood));
}}

function frameBounds(rec) {{
  if (loopMode === "sustain" && Array.isArray(rec.loop) && rec.loop.length === 2) return rec.loop;
  return [0, rec.durations.length - 1];
}}

function nextFrameIndex(rec, step = 1) {{
  const [lo, hi] = frameBounds(rec);
  const span = Math.max(1, hi - lo + 1);
  if (rec.frame < lo || rec.frame > hi) return step >= 0 ? lo : hi;
  return lo + ((rec.frame - lo + step + span) % span);
}}

function drawCard(rec) {{
  const src = sheetFor(rec); if (!src) return;
  const w = Math.round(rec.w * zoom), h = Math.round(rec.h * zoom);
  if (rec.cv.width !== w || rec.cv.height !== h) {{ rec.cv.width = w; rec.cv.height = h; }}
  rec.ctx.imageSmoothingEnabled = false;
  const sx = (rec.frame % rec.cols) * rec.w, sy = Math.floor(rec.frame / rec.cols) * rec.h;
  rec.ctx.clearRect(0, 0, w, h);
  rec.ctx.drawImage(src, sx, sy, rec.w, rec.h, 0, 0, w, h);
}}

function drawSpot() {{
  if (!spot) return;
  const src = sheetFor(spot); if (!src) return;
  const cv = document.getElementById("mCv"), ctx = cv.getContext("2d");
  const w = spot.w * 2, h = spot.h * 2;
  if (cv.width !== w || cv.height !== h) {{ cv.width = w; cv.height = h; }}
  ctx.imageSmoothingEnabled = false;
  const sx = (spot.frame % spot.cols) * spot.w, sy = Math.floor(spot.frame / spot.cols) * spot.h;
  ctx.clearRect(0, 0, w, h);
  ctx.drawImage(src, sx, sy, spot.w, spot.h, 0, 0, w, h);
  document.getElementById("mTitle").textContent = spot.state;
  document.getElementById("mMeta").textContent = `frame ${{spot.frame + 1}}/${{spot.durations.length}} · loop [${{spot.loop[0]}}..${{spot.loop[1]}}]`;
}}

function tick(now) {{
  if (playing) {{
    let spotChanged = false;
    for (const r of items) {{
      if (!r.img || r.durations.length <= 1) continue;
      if (!r.nextAt) {{
        r.nextAt = now + r.durations[r.frame] / speed;
      }} else if (now >= r.nextAt) {{
        r.frame = nextFrameIndex(r, 1);
        r.nextAt = now + r.durations[r.frame] / speed;
        drawCard(r);
        if (r === spot) spotChanged = true;
      }}
    }}
    if (spotChanged) drawSpot();
  }}
  requestAnimationFrame(tick);
}}
requestAnimationFrame(tick);

const closeModal = () => {{ spot = null; document.getElementById("modal").classList.remove("open"); }};
const stepSpot = (delta) => {{
  if (!spot) return;
  playing = false;
  document.getElementById("playBtn").textContent = "Play";
  spot.frame = nextFrameIndex(spot, delta);
  drawCard(spot);
  drawSpot();
}};
document.getElementById("playBtn").onclick = (e) => {{
  playing = !playing;
  e.target.textContent = playing ? "Pause" : "Play";
  if (playing) items.forEach((r) => {{ r.nextAt = 0; }});
}};
document.getElementById("loopSel").onchange = (e) => {{
  loopMode = e.target.value;
  items.forEach((r) => {{ r.frame = frameBounds(r)[0]; r.nextAt = 0; drawCard(r); }});
  drawSpot();
}};
document.getElementById("speedSel").onchange = (e) => {{
  speed = Number(e.target.value);
  items.forEach((r) => {{ r.nextAt = 0; }});
}};
document.getElementById("moodSel").onchange = (e) => {{ mood = e.target.value; items.forEach(drawCard); drawSpot(); }};
document.getElementById("bgSel").onchange = (e) => {{ document.body.className = e.target.value; }};
document.getElementById("zoomSel").onchange = (e) => {{ zoom = Number(e.target.value); items.forEach(drawCard); }};
document.getElementById("prevBtn").onclick = () => stepSpot(-1);
document.getElementById("nextBtn").onclick = () => stepSpot(1);
document.getElementById("closeBtn").onclick = closeModal;
document.getElementById("modal").onclick = (e) => {{ if (e.target.id === "modal") closeModal(); }};
document.addEventListener("keydown", (e) => {{
  if (!spot) return;
  if (e.key === "Escape") closeModal();
  else if (e.key === "ArrowLeft") stepSpot(-1);
  else if (e.key === "ArrowRight") stepSpot(1);
}});
</script>
</body>
</html>
"""
    out_path.write_text(doc, encoding="utf-8")


def _load_manifest(work_dir: Path) -> tuple[dict, str, int, int, int, dict, list[str], str | None]:
    manifest_path = work_dir / "manifest.json"
    if not manifest_path.is_file():
        raise SystemExit(f"manifest.json not found in {work_dir}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"{manifest_path}: invalid JSON ({exc})") from exc
    if not isinstance(manifest, dict):
        raise SystemExit(f"{manifest_path}: root must be a JSON object")

    skin_id = str(manifest.get("id") or "").strip()
    if not SKIN_ID_RE.fullmatch(skin_id) or skin_id in RESERVED_IDS:
        raise SystemExit(f"{manifest_path}: invalid id {skin_id!r}")

    fsize = manifest.get("frame_size", [150, 120])
    if not (isinstance(fsize, list) and len(fsize) == 2 and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in fsize)):
        raise SystemExit(f"{manifest_path}: frame_size must be [w, h] positive ints (got {fsize!r})")
    target_w, target_h = fsize

    default_cols = int(manifest.get("cols", 10))
    if default_cols <= 0:
        raise SystemExit(f"{manifest_path}: cols must be > 0 (got {default_cols!r})")
    states_cfg = manifest.get("states") or {}
    if not isinstance(states_cfg, dict):
        raise SystemExit(f"{manifest_path}: states must be a JSON object")

    raw_vars = manifest.get("variants") or []
    if not isinstance(raw_vars, list) or not all(isinstance(v, str) and SKIN_ID_RE.fullmatch(v) and v not in RESERVED_IDS for v in raw_vars):
        raise SystemExit(f"{manifest_path}: invalid variants list {raw_vars!r}")
    variants = list(raw_vars)
    default_var = manifest.get("defaultVariant") or (variants[0] if variants else None)
    if variants and default_var not in variants:
        raise SystemExit(f"{manifest_path}: defaultVariant {default_var!r} not in variants {variants}")

    return manifest, skin_id, target_w, target_h, default_cols, states_cfg, variants, default_var


def _parse_state_filter(spec: str | None) -> set[str] | None:
    if spec is None:
        return None
    picked: set[str] = set()
    for raw in spec.split(","):
        st = raw.strip()
        if not st:
            continue
        if st not in ALL_STATES:
            raise SystemExit(f"Unknown state {st!r} in --states")
        picked.add(st)
    if not picked:
        raise SystemExit("--states cannot be empty")
    return picked


def cmd_preview(args: argparse.Namespace) -> int:
    work_dir = Path(args.work_dir)
    manifest, _skin_id, target_w, target_h, default_cols, states_cfg, variants, default_var = _load_manifest(work_dir)

    if args.variant:
        if args.variant not in variants:
            raise SystemExit(f"Unknown variant {args.variant!r}; declared: {variants}")
        vr = work_dir if args.variant == default_var else (work_dir / "variants" / args.variant)
    else:
        vr = work_dir

    sel_states = _parse_state_filter(args.states)

    loaded: list[tuple[str, list[bytearray], dict]] = []
    for st in ALL_STATES:
        res = _load_state_rgba_tiles(st, vr, target_w, target_h, default_cols, states_cfg.get(st, {}), args.resize)
        if res is not None:
            tiles, meta = res
            loaded.append((st, tiles, meta))
    if not loaded:
        raise SystemExit(f"No PNGs found under {vr}/frames or {vr}/sheets to preview")

    if sel_states:
        missing = sel_states - {st for st, _, _ in loaded}
        if missing:
            raise SystemExit(f"Requested --states not found in {vr}: {', '.join(sorted(missing))}")
        if args.gif_out and len(sel_states) > 1 and not args.with_grid_gif:
            raise SystemExit("--gif-out with multiple --states requires --with-grid-gif (individual GIFs go to previews/<state>.gif)")

    html_path = Path(args.html_out) if args.html_out else (vr / "preview.html")
    gif_path = Path(args.gif_out) if args.gif_out else (vr / "preview.gif")

    if variants and not args.variant:
        print(f"INFO: previewing default variant {default_var!r}; pass --variant <name> for others: {', '.join(variants)}")

    if not args.no_html:
        html_path.parent.mkdir(parents=True, exist_ok=True)
        _build_preview_html(manifest, loaded, html_path)
        print(f"OK: wrote live animation player {html_path} ({len(loaded)} states) -> {html_path.resolve().as_uri()}")

    if not args.no_gif:
        if sel_states or args.all_gifs:
            per_dir = vr / "previews"
            for st, tiles, meta in loaded:
                if sel_states and st not in sel_states:
                    continue
                sgif = Path(args.gif_out) if (args.gif_out and sel_states and len(sel_states) == 1 and not args.with_grid_gif) else (per_dir / f"{st}.gif")
                sgif.parent.mkdir(parents=True, exist_ok=True)
                _build_state_gif(st, tiles, meta, sgif)
                print(f"OK: wrote state GIF {sgif} ({len(tiles)} frames)")
        if not sel_states or args.with_grid_gif:
            gif_path.parent.mkdir(parents=True, exist_ok=True)
            gw, gh, n_ticks = _build_preview_gif(loaded, gif_path)
            print(f"OK: wrote animated GIF grid {gif_path} ({gw}x{gh}, {n_ticks} frames, {len(loaded)} states)")
        elif not args.gif_out and gif_path.exists():
            print(f"NOTE: left existing {gif_path.name} unchanged for speed; inspect previews/<state>.gif or pass --with-grid-gif")

    if args.open and not args.no_html:
        webbrowser.open(html_path.resolve().as_uri())
    return 0


# ---------------------------------------------------------------------------
# Subcommand: build
# ---------------------------------------------------------------------------

def _write_state_outputs(
    st: str,
    vr: Path,
    out_dir: Path,
    target_w: int,
    target_h: int,
    default_cols: int,
    st_cfg: dict,
    resize_mode: str,
    dry_run: bool,
) -> bool:
    loaded = _load_state_rgba_tiles(st, vr, target_w, target_h, default_cols, st_cfg, resize_mode)
    if loaded is None:
        return False
    tiles, meta = loaded
    fw, fh, cols, loop = meta["w"], meta["h"], meta["cols"], meta["loop"]
    n = len(tiles)
    sw, sh, sheet_buf = _pack_tiles_rgba(tiles, fw, fh, cols)

    if not dry_run:
        try:
            from PIL import Image  # type: ignore
        except ImportError:
            Image = None

        out_dir.mkdir(parents=True, exist_ok=True)
        webp_path = out_dir / f"{st}.webp"
        if Image is not None:
            Image.frombytes("RGBA", (sw, sh), bytes(sheet_buf)).save(webp_path, lossless=True, method=6)
        else:
            if not (shutil.which("ffmpeg") or shutil.which("cwebp")):
                raise SystemExit("build needs Pillow, ffmpeg, or cwebp (e.g. `uv run --with pillow ...`)")
            with tempfile.TemporaryDirectory(prefix=f"atom_{st}_") as tmp:
                tmp_png = Path(tmp) / f"{st}.png"
                tmp_png.write_bytes(_encode_png_rgba_bytes(sw, sh, sheet_buf))
                if not _encode_webp_external(tmp_png, webp_path):
                    raise SystemExit(
                        f"build failed encoding {webp_path}: ffmpeg lacks libwebp and cwebp unavailable/failed (try `uv run --with pillow ...`)"
                    )
        (out_dir / f"{st}.json").write_text(json.dumps(meta) + "\n", encoding="utf-8")

    print(f"built {out_dir / st}.webp: {n} frames ({fw}x{fh}, cols={cols}, loop={loop[0]}..{loop[1]})")
    return True


def cmd_build(args: argparse.Namespace) -> int:
    work_dir = Path(args.work_dir)
    manifest, skin_id, target_w, target_h, default_cols, states_cfg, variants, default_var = _load_manifest(work_dir)
    out_root = Path(args.out) if args.out else (ROOT / "assets" / skin_id)
    filter_states = _parse_state_filter(args.states)

    targets = (
        [(v, work_dir if v == default_var else (work_dir / "variants" / v), out_root if v == default_var else (out_root / "variants" / v)) for v in variants]
        if variants
        else [(None, work_dir, out_root)]
    )

    built_any = False
    for vname, vr, odir in targets:
        built_states: list[str] = []
        for st in ALL_STATES:
            if filter_states and st not in filter_states:
                continue
            if _write_state_outputs(st, vr, odir, target_w, target_h, default_cols, states_cfg.get(st, {}), args.resize, args.dry_run):
                built_states.append(st)
                built_any = True
        if odir.is_dir() and not args.dry_run and not filter_states:
            stale_stems = sorted({
                p.stem
                for ext in ("*.webp", "*.json")
                for p in odir.glob(ext)
                if p.stem in ALL_STATES and p.stem not in built_states
            })
            if args.clean_out:
                for st in stale_stems:
                    (odir / f"{st}.webp").unlink(missing_ok=True)
                    (odir / f"{st}.json").unlink(missing_ok=True)
            elif stale_stems:
                print(f"WARN:  {len(stale_stems)} stale state file(s) in {odir} ({', '.join(stale_stems)}); re-run with --clean-out to remove")
        if not built_states:
            label = f"variant {vname}" if vname else skin_id
            print(f"WARN: no PNG frames or sheets found for {label} under {vr}")

    if not args.dry_run and not filter_states and (out_root / "variants").is_dir():
        active_vars = {v for v in variants if v != default_var}
        for vp in (out_root / "variants").iterdir():
            if vp.is_dir() and vp.name not in active_vars:
                if args.clean_out:
                    shutil.rmtree(vp)
                else:
                    print(f"WARN:  stale variant directory {vp}; re-run with --clean-out to remove")

    if not built_any:
        raise SystemExit("Nothing built: add PNGs under frames/<state>/ or sheets/<state>.png first")

    skin_meta: dict = {
        "name": manifest.get("name", skin_id),
        "tagline": manifest.get("tagline", ""),
        "accent": manifest.get("accent", "#38bdf8"),
        "order": manifest.get("order", 10),
    }
    if variants:
        skin_meta["defaultVariant"] = default_var
        skin_meta["variants"] = variants

    if not args.dry_run:
        out_root.mkdir(parents=True, exist_ok=True)
        (out_root / "skin.json").write_text(json.dumps(skin_meta, indent=2) + "\n", encoding="utf-8")
        errors, warnings, infos = VS.validate_folder(out_root)
        for info in infos:
            print(f"INFO:  {info}")
        for w in warnings:
            print(f"WARN:  {w}")
        for e in errors:
            print(f"ERROR: {e}")
        if errors:
            return 1
    return 0


# ---------------------------------------------------------------------------
# Subcommand: check (structural + optional PR contribution readiness)
# ---------------------------------------------------------------------------

def _git_changed_paths() -> list[str]:
    if not (ROOT / ".git").exists() or not shutil.which("git"):
        return []
    res = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"], capture_output=True, text=True)
    if res.returncode != 0:
        return []
    paths: list[str] = []
    for line in res.stdout.splitlines():
        if len(line) <= 3:
            continue
        p = line[3:].strip()
        if " -> " in p:
            p = p.split(" -> ", 1)[1].strip()
        paths.append(p.strip('"').replace("\\", "/"))
    return paths


_VARIANT_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _pr_check_dir(d: Path, label: str, errors: list[str], warnings: list[str]) -> None:
    missing_states = [st for st in ALL_STATES if not (d / f"{st}.json").is_file() or not (d / f"{st}.webp").is_file()]
    if missing_states:
        errors.append(f"[PR {label}] Missing states for built-in CI (requires all 19): {', '.join(missing_states)}")

    for st in ALL_STATES:
        jp = d / f"{st}.json"
        wp = d / f"{st}.webp"
        if not jp.is_file():
            continue
        if wp.is_file() and wp.stat().st_size > 250_000:
            warnings.append(f"[PR {label}] {st}.webp is {wp.stat().st_size // 1024} KB (>250 KB); consider quantized alpha")
        try:
            meta = json.loads(jp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue
        if (meta.get("w"), meta.get("h")) != (150, 120):
            errors.append(f"[PR {label}] {st}.json is {meta.get('w')}x{meta.get('h')}; built-in CI requires 150x120")
        cols = meta.get("cols")
        if not isinstance(cols, int) or isinstance(cols, bool) or not (1 <= cols <= 10):
            errors.append(f"[PR {label}] {st}.json: cols={cols!r} must be an int in 1..10")

        durs = meta.get("durations")
        n = len(durs) if isinstance(durs, list) else 0
        loop = meta.get("loop")
        valid_loop = (
            isinstance(loop, list)
            and len(loop) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) for v in loop)
            and 0 <= loop[0] <= loop[1] < n
        )
        if not valid_loop:
            errors.append(f"[PR {label}] {st}.json: explicit valid 'loop' [lo, hi] required by tests/test_atom_launch.py")
        if st in ("angry", "sad"):
            if n != 42:
                errors.append(f"[PR {label}] {st}.json: expected 42 frames for built-in CI (got {n})")
            if loop != [6, 35]:
                errors.append(f"[PR {label}] {st}.json: expected loop [6, 35] for built-in CI (got {loop!r})")
        elif st == "dance":
            if n != 40:
                errors.append(f"[PR {label}] dance.json: expected 40 frames for built-in CI (got {n})")
            if loop != [5, 34]:
                errors.append(f"[PR {label}] dance.json: expected loop [5, 34] for built-in CI (got {loop!r})")
            if not (isinstance(durs, list) and durs and durs[0] == 65):
                first_d = durs[0] if isinstance(durs, list) and durs else None
                errors.append(f"[PR {label}] dance.json: expected durations[0] == 65 for built-in CI (got {first_d!r})")


def cmd_check(args: argparse.Namespace) -> int:
    skin_dir = Path(args.skin_dir)
    errors, warnings, infos = VS.validate_folder(skin_dir)

    if args.pr:
        meta_path = skin_dir / "skin.json"
        variants: list[str] = []
        default_var: str | None = None
        if not meta_path.is_file():
            if skin_dir.name != "atom":
                errors.append("[PR] skin.json is required for built-in repository skins")
        else:
            try:
                smeta = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(smeta, dict):
                    raw_vars = smeta.get("variants")
                    if isinstance(raw_vars, list):
                        for v in raw_vars:
                            if isinstance(v, str) and _VARIANT_RE.fullmatch(v) and v not in variants:
                                variants.append(v)
                    dv = smeta.get("defaultVariant")
                    if isinstance(dv, str) and _VARIANT_RE.fullmatch(dv) and dv in variants:
                        default_var = dv
                    elif variants:
                        default_var = variants[0]
            except (OSError, ValueError):
                pass

        _pr_check_dir(skin_dir, skin_dir.name, errors, warnings)
        for v in variants:
            if v != default_var:
                _pr_check_dir(skin_dir / "variants" / v, f"{skin_dir.name}/{v}", errors, warnings)

        changed = _git_changed_paths()
        art_touched = [p for p in changed if p == "art" or p.startswith("art/")]
        if art_touched:
            errors.append(f"[PR] AGENTS.md forbids modifying art/: {', '.join(art_touched)}")
        leftover_work = [p for p in changed if p.startswith(DEFAULT_WORK_ROOT) or p.startswith("_site")]
        if leftover_work:
            warnings.append(f"[PR] Clean staging/gallery outputs before committing: {', '.join(leftover_work[:5])}")

        test_path = ROOT / "tests" / "test_atom_launch.py"
        if test_path.is_file():
            test_src = test_path.read_text(encoding="utf-8")
            if f'"{skin_dir.name}"' not in test_src and f"'{skin_dir.name}'" not in test_src:
                warnings.append(
                    f"[PR] Update tests/test_atom_launch.py (load_skin_names, load_skin_catalog, asset_dirs) for '{skin_dir.name}'"
                )
        infos.append("[PR] Note how you'd like to be credited in the PR description (only update README.md if states/CLI flags/install steps change).")
        infos.append("[PR] Open your PR against the 'testing' branch (NOT 'main').")

    for info in infos:
        print(f"INFO:  {info}")
    for w in warnings:
        print(f"WARN:  {w}")
    for e in errors:
        print(f"ERROR: {e}")

    if not errors:
        print(f"OK: {skin_dir} passed {'PR readiness' if args.pr else 'validation'} ({len(warnings)} warning(s))")
        return 0
    return 1


# ---------------------------------------------------------------------------
# Subcommand: verify (runs Atom CI checks)
# ---------------------------------------------------------------------------

def cmd_verify(_args: argparse.Namespace) -> int:
    py = sys.executable
    py_files = [
        "atom_hook.py", "atom_launch.py", "atom_status.py", "atom_cli_setup.py",
        "tools/make_sprite.py", "tools/trigger_state.py",
        *sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "tools").glob("render_*.py")),
    ]
    try:
        print("[verify] py_compile...")
        subprocess.run([py, "-m", "py_compile", *py_files], cwd=ROOT, check=True)

        if os.name != "nt" and shutil.which("bash"):
            print("[verify] bash -n...")
            subprocess.run(
                ["bash", "-n", "install.sh", "tools/build_assets.sh", "packaging/aur/PKGBUILD", "packaging/aur/antigravity-atom-git.install"],
                cwd=ROOT,
                check=True,
            )

        print("[verify] bootstrap size & JS syntax...")
        check_js = (
            "import subprocess, sys\n"
            "sys.path.insert(0, '.')\n"
            "import atom_launch\n"
            "s = atom_launch.build_bootstrap_script()\n"
            "assert len(s.encode('utf-8')) < atom_launch.BOOTSTRAP_MAX_BYTES, len(s.encode('utf-8'))\n"
            "for js in (s, atom_launch.build_lab_script(), atom_launch.build_swarm_script()):\n"
            "    subprocess.run(['node', '--check', '-'], input=js, text=True, encoding='utf-8', check=True)\n"
        )
        subprocess.run([py, "-c", check_js], cwd=ROOT, check=True)

        print("[verify] python unittest...")
        subprocess.run([py, "-m", "unittest", "discover", "-s", "tests", "-v"], cwd=ROOT, check=True)

        print("[verify] node tests/test_atom_inject.mjs...")
        subprocess.run(["node", "--test", "tests/test_atom_inject.mjs"], cwd=ROOT, check=True)
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"[verify] failed at step: {' '.join(map(str, exc.cmd))} (exit {exc.returncode})") from exc
    print("OK: all CI checks passed")
    return 0


# ---------------------------------------------------------------------------
# Subcommand: clean
# ---------------------------------------------------------------------------

def cmd_clean(args: argparse.Namespace) -> int:
    target = Path(args.work_dir).resolve()
    if not target.exists():
        print(f"OK: nothing to clean ({target} does not exist)")
        return 0
    if not (target / "manifest.json").is_file():
        raise SystemExit(f"Refusing to delete {target}: no manifest.json found (only cleans init workspaces)")
    if (ROOT / "assets").resolve() in target.parents or (ROOT / "art").resolve() in target.parents:
        raise SystemExit("Refusing to delete inside assets/ or art/")
    shutil.rmtree(target)
    parent = target.parent
    if parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()
    print(f"OK: cleaned staging workspace {target}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Scaffold PNG workspace before drawing")
    p_init.add_argument("skin_id", help="Lowercase skin folder id (e.g. cyber-cat)")
    p_init.add_argument("--name", help="Display name for Atom Lab")
    p_init.add_argument("--tagline", help="Short tagline for Atom Lab")
    p_init.add_argument("--accent", default="#38bdf8", help="Accent hex colour (default #38bdf8)")
    p_init.add_argument("--order", type=int, default=10, help="Sort order in Atom Lab")
    p_init.add_argument("--size", default="150x120", help="Frame WxH (default 150x120)")
    p_init.add_argument("--cols", type=int, default=10, help="Sheet columns (default 10)")
    p_init.add_argument("--duration-ms", type=int, default=100, help="Default frame ms (dance defaults to 65)")
    p_init.add_argument("--fps", type=float, help="Alternative to --duration-ms (e.g. --fps 12)")
    p_init.add_argument("--states", default="all", help="'all' or comma-separated state list")
    p_init.add_argument("--variants", default="", help="Optional comma-separated model variants")
    p_init.add_argument("--work-dir", default=DEFAULT_WORK_ROOT, help=f"Staging root (default {DEFAULT_WORK_ROOT})")
    p_init.add_argument("--assets-dir", default=str(ROOT / "assets"), help="Assets root for collision check")
    p_init.add_argument("--force", action="store_true", help="Allow reusing existing workspace or assets id")
    p_init.set_defaults(func=cmd_init)

    p_prev = sub.add_parser("preview", help="Generate moving preview.html and animated GIFs")
    p_prev.add_argument("work_dir", help="Path to <work-dir>/<skin-id>")
    p_prev.add_argument("--variant", help="Preview a specific variant from manifest.json")
    p_prev.add_argument("--states", help="Comma-separated changed states to output fast previews/<state>.gif")
    p_prev.add_argument("--all-gifs", action="store_true", help="Also write previews/<state>.gif for every state")
    p_prev.add_argument("--with-grid-gif", action="store_true", help="Rebuild full preview.gif even when --states is set")
    p_prev.add_argument("--resize", choices=("none", "nearest", "lanczos"), default="none")
    p_prev.add_argument("--html-out", help="Custom output HTML path")
    p_prev.add_argument("--gif-out", help="Custom output animated GIF path")
    p_prev.add_argument("--no-html", action="store_true", help="Skip generating preview.html")
    p_prev.add_argument("--no-gif", action="store_true", help="Skip generating animated GIFs")
    p_prev.add_argument("--open", action="store_true", help="Open preview.html in default browser")
    p_prev.set_defaults(func=cmd_preview)

    p_build = sub.add_parser("build", help="Pack PNG frames/sheets into assets/<skin>/ WebP + JSON")
    p_build.add_argument("work_dir", help="Path to <work-dir>/<skin-id>")
    p_build.add_argument("--out", help="Output folder (default: assets/<skin-id>)")
    p_build.add_argument("--states", help="Comma-separated subset of states to build")
    p_build.add_argument("--resize", choices=("none", "nearest", "lanczos"), default="none", help="Resize mismatched PNGs")
    p_build.add_argument("--clean-out", action="store_true", help="Remove stale state files in output folder")
    p_build.add_argument("--dry-run", action="store_true", help="Verify inputs without writing files")
    p_build.set_defaults(func=cmd_build)

    p_chk = sub.add_parser("check", help="Validate built skin (add --pr for upstream readiness)")
    p_chk.add_argument("skin_dir", help="Path to assets/<skin-id>")
    p_chk.add_argument("--pr", action="store_true", help="Run upstream PR / CI readiness checks")
    p_chk.set_defaults(func=cmd_check)

    p_ver = sub.add_parser("verify", help="Run full repository CI check suite")
    p_ver.set_defaults(func=cmd_verify)

    p_cln = sub.add_parser("clean", help="Remove staging PNG workspace before commit")
    p_cln.add_argument("work_dir", help="Path to <work-dir>/<skin-id>")
    p_cln.set_defaults(func=cmd_clean)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
