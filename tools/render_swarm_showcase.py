#!/usr/bin/env python3
"""Swarm showcase: the Orchestrator lead delegates, three mini-Atoms in their
model outfits walk out, work, and walk back in.

  python3 tools/render_swarm_showcase.py                # -> assets/swarm_showcase.webp
  python3 tools/render_swarm_showcase.py --out /tmp/swarm.webp --gif /tmp/swarm.gif

Built from the shipped Nobility Outfits sheets (assets/v2-wardrobe), following
atom_swarm.js: minis are ~0.44x the lead and line up beside it, the lead grows
while it has a crew, walking minis use their idle sheet and hop, and working
minis play their own state. Needs Pillow (asset authoring only).
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
WARDROBE = ROOT / "assets" / "v2-wardrobe"

FRAME_MS = 100
LEAD_IDLE_K, LEAD_SWARM_K = 2.5, 3.0  # V2 cells are 2px, so 2.5x stays crisp
MINI_K = 1.5  # 3px cells; a touch bigger than in-app (0.44) so the crew reads in a card
GAP = 14
PAD_X, PAD_TOP, PAD_BOTTOM = 24, 16, 8

# (outfit, working state): the models trigger_state.py uses for --swarm 3
CREW = [("hydrogen", "thinking"), ("neon", "exploring"), (None, "typing")]  # None = carbon, the default outfit

T_DELEGATE = 900
T_GROW = 380
T_BORN = 1150
STAGGER = 140
WALK_MS = 820
T_LEAVE = 5300
LEAVE_STAGGER = 160
LEAVE_MS = 640
T_DONE = T_LEAVE + LEAVE_STAGGER * 2 + LEAVE_MS + 80
TOTAL = T_DONE + 3600


class Sheet:
    def __init__(self, variant: str | None, state: str):
        base = WARDROBE / "variants" / variant if variant else WARDROBE
        meta = json.loads((base / f"{state}.json").read_text())
        img = Image.open(base / f"{state}.webp").convert("RGBA")
        w, h, cols = meta["w"], meta["h"], meta["cols"]
        n = len(meta["durations"])
        self.w, self.h = w, h
        self.frames = [img.crop(((i % cols) * w, (i // cols) * h, (i % cols + 1) * w, (i // cols + 1) * h)) for i in range(n)]
        self.durs = meta["durations"]
        self.lo, self.hi = meta["loop"]
        # visible pixels of the first frame: (left, top, right, bottom) inside the 150x120 cell
        self.box = self.frames[0].getbbox() or (0, 0, w, h)

    def at(self, ms: float, loop: bool = True) -> Image.Image:
        """Frame `ms` after the state started: intro, then loop (or play once and hold)."""
        t = max(0.0, ms)
        i = 0
        while True:
            if i > self.hi and loop:
                i = self.lo
            if i >= len(self.frames):
                return self.frames[-1]
            if t < self.durs[i]:
                return self.frames[i]
            t -= self.durs[i]
            i += 1


def smooth(t: float) -> float:
    c = min(1.0, max(0.0, t))
    return c * c * (3 - 2 * c)


def scaled(img: Image.Image, k: float, alpha: float = 1.0) -> Image.Image:
    out = img.resize((max(1, round(img.width * k)), max(1, round(img.height * k))), Image.NEAREST)
    if alpha < 1:
        a = out.getchannel("A").point(lambda v: round(v * alpha))
        out.putalpha(a)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "assets" / "swarm_showcase.webp"))
    ap.add_argument("--gif", help="also write a GIF on this background colour (#0d1326)")
    args = ap.parse_args()

    lead = {s: Sheet("orchestrator", s) for s in ("idle", "delegating", "done")}
    crew = [(Sheet(v, "idle"), Sheet(v, st)) for v, st in CREW]
    lw, lh = lead["idle"].w, lead["idle"].h
    lb = lead["idle"].box
    mb = crew[0][0].box
    mvis = round((mb[2] - mb[0]) * MINI_K)  # visible width of a mini
    lead_vis_max = round((lb[2] - lb[0]) * LEAD_SWARM_K)

    W = PAD_X * 2 + lead_vis_max + len(CREW) * (mvis + GAP) + 10
    H = PAD_TOP + round((lb[3] - min(lb[1], 0)) * LEAD_SWARM_K) + PAD_BOTTOM
    floor = H - PAD_BOTTOM
    lead_vis_right = W - PAD_X

    def put(img, k, vis_left, alpha=1.0, lift=0.0):
        """Paste sheet frame `img` at scale k so its visible left edge is at vis_left and its feet on the floor."""
        S = scaled(img, k, alpha)
        return S, round(vis_left - mb_or(img)[0] * k), round(floor - mb_or(img)[3] * k - lift)

    boxes = {}

    def mb_or(img):
        return boxes.get(id(img), mb)

    frames = []
    for f in range(TOTAL // FRAME_MS):
        t = f * FRAME_MS
        canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))

        # lead: idle -> delegating (grows) -> done (shrinks back)
        if t < T_DELEGATE:
            lk, limg = LEAD_IDLE_K, lead["idle"].at(t)
        elif t < T_DONE:
            lk = LEAD_IDLE_K + (LEAD_SWARM_K - LEAD_IDLE_K) * smooth((t - T_DELEGATE) / T_GROW)
            limg = lead["delegating"].at(t - T_DELEGATE)
        else:
            lk = LEAD_SWARM_K + (LEAD_IDLE_K - LEAD_SWARM_K) * smooth((t - T_DONE) / T_GROW)
            limg = lead["done"].at(t - T_DONE, loop=False)
        lead_vis_left = lead_vis_right - (lb[2] - lb[0]) * lk
        L = scaled(limg, lk)
        lx, ly = round(lead_vis_left - lb[0] * lk), round(floor - lb[3] * lk)
        origin = lead_vis_left + 10  # minis step out from the lead's side

        minis = []
        for i, (idle, work) in enumerate(crew):
            born = T_BORN + i * STAGGER
            if t < born:
                continue
            slot = lead_vis_left - GAP - mvis - i * (mvis + GAP)
            leave = T_LEAVE + (len(CREW) - 1 - i) * LEAVE_STAGGER  # the far one leaves first
            k, alpha, hop = 1.0, 1.0, 0.0
            if t < born + WALK_MS:
                p = (t - born) / WALK_MS
                x = origin + (slot - origin) * smooth(p)
                e = smooth(min(1.0, p / 0.28))
                k, alpha = 0.45 + 0.55 * e, min(1.0, e * 1.15)
                hop = abs(math.sin(p * math.pi * 3)) * 10
                img = idle.at(t - born)
            elif t < leave:
                x, img = slot, work.at(t - born - WALK_MS)
            elif t < leave + LEAVE_MS:
                p = (t - leave) / LEAVE_MS
                x = slot + (origin - slot) * smooth(p)
                hop = abs(math.sin(p * math.pi * 3)) * 10
                fade = smooth((p - 0.7) / 0.3)
                k, alpha = 1.0 - 0.55 * fade, 1.0 - fade
                img = idle.at(t - leave)
            else:
                continue
            kk = MINI_K * k
            vis_left = x + mvis * (1 - k) / 2
            minis.append(put(img, kk, vis_left, alpha, hop))

        canvas.alpha_composite(L, (lx, ly)) if lx >= 0 and ly >= 0 else canvas.paste(L, (lx, ly), L)
        for M, x, y in minis:
            canvas.paste(M, (x, y), M) if x < 0 or y < 0 else canvas.alpha_composite(M, (x, y))
        frames.append(canvas)

    out = Path(args.out)
    frames[0].save(out, save_all=True, append_images=frames[1:], duration=FRAME_MS, loop=0,
                   lossless=True, method=6)
    print(f"{out}  {W}x{H}  {len(frames)} frames  {out.stat().st_size / 1e6:.2f} MB")
    if args.gif:
        bg = Image.new("RGBA", (W, H), (13, 19, 38, 255))
        g = [Image.alpha_composite(bg, fr).convert("RGB") for fr in frames]
        g[0].save(args.gif, save_all=True, append_images=g[1:], duration=FRAME_MS, loop=0)
        print(args.gif)


if __name__ == "__main__":
    main()
