#!/usr/bin/env python3
"""Standalone validator for an Atom skin folder against true runtime contracts.

Zero outer dependencies (stdlib-only; optional Pillow enables deeper checks).
Only enforces technical engine invariants—never restricts art style, palette,
aspect ratio, eye design, or choreography.

Usage:
  python3 validate_skin.py path/to/skin-dir
"""

from __future__ import annotations

import argparse
import json
import re
import struct
import sys
from pathlib import Path

STATES = (
    "idle", "thinking", "typing", "working", "exploring", "running",
    "delegating", "asking", "listening", "watching", "closed",
    "angry", "canceled", "dance", "done", "error", "happy", "sad", "tired",
)
HEX_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")
VARIANT_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _is_pos_int(val: object) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val > 0


def _is_nonneg_int(val: object) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def webp_dimensions(path: Path) -> tuple[int, int] | None:
    """Read (width, height) from a RIFF WebP header using stdlib only."""
    data = path.read_bytes()
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        w = 1 + int.from_bytes(data[24:27], "little")
        h = 1 + int.from_bytes(data[27:30], "little")
        return w, h
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        bits = struct.unpack_from("<I", data, 21)[0]
        w = (bits & 0x3FFF) + 1
        h = ((bits >> 14) & 0x3FFF) + 1
        return w, h
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        w, h = struct.unpack_from("<HH", data, 26)
        return w & 0x3FFF, h & 0x3FFF
    return None


def is_animated_webp(path: Path) -> bool:
    """Return True if a RIFF WebP file has the VP8X animation flag or an ANIM chunk."""
    data = path.read_bytes()
    if len(data) < 21 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return False
    if data[12:16] == b"VP8X" and (data[20] & 0x02):
        return True
    pos = 12
    n = len(data)
    while pos + 8 <= n:
        tag = data[pos : pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        if tag == b"ANIM":
            return True
        pos += 8 + size + (size & 1)
    return False


def validate_folder(skin_dir: Path, *, is_variant: bool = False) -> tuple[list[str], list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    infos: list[str] = []

    if not skin_dir.is_dir():
        return [f"Directory not found: {skin_dir}"], [], []

    variant_names: list[str] = []
    default_variant: str | None = None
    if not is_variant:
        meta_path = skin_dir / "skin.json"
        if meta_path.is_file():
            try:
                smeta = json.loads(meta_path.read_text(encoding="utf-8"))
                if not isinstance(smeta, dict):
                    errors.append("skin.json: root must be a JSON object")
                    smeta = {}
                accent = smeta.get("accent")
                if accent is not None and not (isinstance(accent, str) and HEX_RE.fullmatch(accent.strip())):
                    errors.append(f"skin.json: invalid accent hex {accent!r}")
                raw_vars = smeta.get("variants")
                if raw_vars is not None:
                    if not isinstance(raw_vars, list) or not all(isinstance(v, str) for v in raw_vars):
                        errors.append("skin.json: 'variants' must be a list of strings")
                    else:
                        for v in raw_vars:
                            if not VARIANT_RE.fullmatch(v):
                                errors.append(f"skin.json: invalid variant name {v!r} (must match ^[A-Za-z0-9_-]+$)")
                            else:
                                variant_names.append(v)
                        if len(set(variant_names)) != len(variant_names):
                            errors.append("skin.json: duplicate entries in 'variants'")
                if "defaultVariant" in smeta:
                    dv = smeta.get("defaultVariant")
                    if not isinstance(dv, str) or dv not in variant_names:
                        errors.append(f"skin.json: defaultVariant {dv!r} must match one of variants {variant_names}")
                    else:
                        default_variant = dv
                elif variant_names:
                    default_variant = variant_names[0]
            except (OSError, ValueError) as exc:
                errors.append(f"skin.json: invalid JSON ({exc})")
        else:
            infos.append("skin.json omitted (Atom Lab will derive title from folder name)")

    if not (skin_dir / "idle.json").is_file() or not (skin_dir / "idle.webp").is_file():
        errors.append("Missing required idle.json / idle.webp (needed for load/fallback)")

    present: list[str] = []
    try:
        from PIL import Image  # type: ignore
    except ImportError:
        Image = None

    for st in STATES:
        jpath = skin_dir / f"{st}.json"
        wpath = skin_dir / f"{st}.webp"
        if not jpath.is_file() and not wpath.is_file():
            continue
        if not jpath.is_file() or not wpath.is_file():
            errors.append(f"{st}: must have both {st}.json and {st}.webp")
            continue

        present.append(st)
        try:
            meta = json.loads(jpath.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"{st}.json: invalid JSON ({exc})")
            continue
        if not isinstance(meta, dict):
            errors.append(f"{st}.json: root must be a JSON object")
            continue

        w, h, cols = meta.get("w"), meta.get("h"), meta.get("cols")
        durs = meta.get("durations")
        loop = meta.get("loop")
        if not (_is_pos_int(w) and _is_pos_int(h)):
            errors.append(f"{st}.json: w and h must be positive ints (got w={w!r}, h={h!r})")
            continue
        if abs((h / w) - 0.8) > 0.03:
            infos.append(f"{st}.json: {w}x{h} is non-5:4 (fine for main Atom/Lab; mini-swarm uses 0.8x height)")
        if not _is_pos_int(cols):
            errors.append(f"{st}.json: invalid cols={cols!r}")
            continue
        if not isinstance(durs, list) or not durs or not all(_is_pos_int(d) for d in durs):
            errors.append(f"{st}.json: durations must be a non-empty list of positive ints")
            continue
        if loop is not None:
            if (
                not isinstance(loop, list) or len(loop) != 2
                or not (_is_nonneg_int(loop[0]) and _is_nonneg_int(loop[1]))
                or not (0 <= loop[0] <= loop[1] < len(durs))
            ):
                errors.append(f"{st}.json: invalid loop={loop!r} for {len(durs)} frames")

        dims = webp_dimensions(wpath)
        exp_w = min(cols, len(durs)) * w
        exp_h = (-(-len(durs) // min(cols, len(durs)))) * h
        animated = False
        if dims is None:
            errors.append(f"{st}.webp: invalid or unreadable WebP header")
        else:
            animated = is_animated_webp(wpath)
            if animated:
                errors.append(f"{st}.webp: animated WebP is not supported; export a static spritesheet grid")
            if dims != (exp_w, exp_h):
                errors.append(f"{st}.webp: dimensions {dims} != expected {(exp_w, exp_h)}")

        if Image is not None and st == "idle" and not animated and dims == (exp_w, exp_h) and w >= 104 and h >= 87:
            try:
                with Image.open(wpath) as im:
                    rgba = im.convert("RGBA")
            except OSError as exc:
                errors.append(f"{st}.webp: unreadable image data ({exc})")
                rgba = None
            if rgba is not None:
                px = rgba.load()
                runs = []
                cur = None
                for x in range(50, 104):
                    lo, hi = 999, -1
                    for y in range(58, 87):
                        r, g, b, a = px[x, y]
                        if a > 200 and r < 35 and g < 35 and b < 35:
                            lo = min(lo, y)
                            hi = max(hi, y)
                    if hi >= lo:
                        if cur is None:
                            cur = [x, x, lo, hi]
                        else:
                            cur[1] = x
                            cur[2] = min(cur[2], lo)
                            cur[3] = max(cur[3], hi)
                    elif cur is not None:
                        runs.append(cur)
                        cur = None
                if cur is not None:
                    runs.append(cur)
                eye_cands = [e for e in runs if 4 <= (e[1] - e[0] + 1) <= 10 and 4 <= (e[3] - e[2] + 1) <= 10]
                if len(eye_cands) > 2:
                    infos.append(
                        f"idle frame 0: {len(eye_cands)} dark 4..10px clusters in x=50..103, y=58..86 "
                        "(check non-eye darks stay >= 42 if using angry/sad moods)"
                    )
                pair = None
                for i in range(len(eye_cands)):
                    for j in range(i + 1, len(eye_cands)):
                        dx = (eye_cands[j][0] + eye_cands[j][1] - eye_cands[i][0] - eye_cands[i][1]) * 0.5
                        dy = abs((eye_cands[j][2] + eye_cands[j][3] - eye_cands[i][2] - eye_cands[i][3]) * 0.5)
                        if 12 <= dx <= 32 and dy <= 5:
                            pair = (eye_cands[i], eye_cands[j])
                            break
                    if pair is not None:
                        break
                if pair is not None:
                    left_eye, right_eye = pair
                    mx = (left_eye[1] + right_eye[0]) >> 1
                    my = left_eye[2] + 1
                    if 0 <= mx < rgba.width and 0 <= my < rgba.height and px[mx, my][3] <= 200:
                        warnings.append(
                            f"idle frame 0: eye-bridge midpoint ({mx}, {my}) is transparent (alpha <= 200); "
                            "tiltMoodEyes() will silently skip mood eye tilting"
                        )

    if Image is None and present:
        infos.append("Pillow not installed: skipped optional pixel check (JSON & WebP header checks passed)")

    for v in variant_names:
        if v == default_variant:
            continue
        vdir = skin_dir / "variants" / v
        ve, vw, vi = validate_folder(vdir, is_variant=True)
        errors.extend(f"[variant {v}] {m}" for m in ve)
        warnings.extend(f"[variant {v}] {m}" for m in vw)
        infos.extend(f"[variant {v}] {m}" for m in vi)

    return errors, warnings, infos


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate an Atom skin folder against runtime contracts.")
    ap.add_argument("skin_dir", nargs="?", help="Path to skin directory (e.g. assets/v2)")
    ap.add_argument("--pr", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.pr:
        target = args.skin_dir or "<skin-dir>"
        print(
            f"HINT: --pr checks are implemented in skin_pipeline.py; run:\n"
            f"  python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py check {target} --pr",
            file=sys.stderr,
        )
        return 2
    if not args.skin_dir:
        ap.print_usage(sys.stderr)
        return 2
    skin_dir = Path(args.skin_dir)
    errors, warnings, infos = validate_folder(skin_dir)
    for info in infos:
        print(f"INFO:  {info}")
    for w in warnings:
        print(f"WARN:  {w}")
    for e in errors:
        print(f"ERROR: {e}")
    if not errors:
        print(f"OK: {skin_dir} passed validation ({len(warnings)} warning(s))")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
