# Making New Atom Skins

Want to give Atom a new look? Community skins are welcome. This guide covers how a skin is laid out, the rules every state has to follow, and how to build and check it. Runtime files (`atom_hook.py` / `atom_launch.py`) stay 100% Python 3 stdlib; only the `tools/` asset generators use `python-cairo`, Pillow and `ffmpeg`.

**One rule for every skin: it must still feel like Atom.** Keep at least one Atom signature so the skin reads as Atom in a new outfit, not a different mascot:

- **Atom's eyes:** the simple dark pixel eyes (they also make the angry `\ /` and sad `/ \` mood tilt work, see section 3)
- **Atom's electrons:** the five orbiting electron dots (see section 4)
- **Atom's beanie:** the rainbow beanie, with or without the pom-pom

Skin ideas from the community are credited as "ideated by" in the README and on the site. Open an issue first if you'd like feedback on an idea before drawing all 19 states.

---

## 1. Asset Directory & Contract

Each skin lives in `assets/<skin-id>/` and is auto-discovered by `atom_launch.load_skin_catalog()`:

```
assets/<skin-id>/
├── skin.json          # Display metadata shown in Atom Lab
├── idle.webp          # Spritesheet (cols <= 10, 150x120 frames)
├── idle.json          # {"w":150,"h":120,"cols":10,"durations":[...],"loop":[lo,hi]}
├── ...                # All 19 required states
└── closed.json
```

### Required `skin.json` fields
```json
{
  "name": "Atom V2",
  "tagline": "Pom-Pom squishy blob · rainbow beanie",
  "accent": "#f472b6",
  "order": 2
}
```
(`atom` is the classic skin, `order: 0` with no `skin.json`; higher `order` skins appear next in Atom Lab. A fresh install starts as `v2`: `FIRST_RUN_SKIN` in `atom_launch.py` and `FIRST_SKIN` in `atom_inject.js` must match. Once the user picks a skin, their choice wins.)

### All 19 Required States & Loop Invariants
Checked automatically by `tests/test_atom_launch.py` (`test_generated_assets_have_valid_loop_metadata`):

| State | Typical frames / loop | Notes |
| --- | --- | --- |
| `idle` | `30` frames, `[0, 29]` | Default resting loop + mid-loop blink |
| `thinking` | `44` frames, `[7, 36]` | 3-phase intro -> loop -> outro |
| `typing` | `50` frames, `[7, 36]` | 3-phase intro -> loop -> outro + 5-dot bar |
| `working` | `40` frames, `[5, 34]` | Spinning pixel gears |
| `exploring` | `40` frames, `[5, 34]` | Document + cyan scan beam |
| `running` | `40` frames, `[5, 34]` | Mini terminal + scrolling emerald lines |
| `delegating` | `40` frames, `[5, 34]` | 3 mini mascot helpers branching overhead |
| `asking` | `36` frames, `[4, 29]` | Pixel speech bubble with `?` |
| `listening` | `30` frames, `[0, 29]` | Attentive loop + subtle soundwave ticks |
| `watching` | `30` frames, `[0, 29]` | Sweeping eye gaze + indicator pips |
| `done` | `36` frames, `[0, 35]` | One-shot celebration reaction |
| `happy` | `36` frames, `[0, 35]` | One-shot joy reaction |
| `dance` | **EXACT `40` frames, `[5, 34]`, `65ms`** | User click / menu Dance |
| `sad` | **EXACT `42` frames, `[6, 35]`** | Sustained reaction / mood |
| `angry` | **EXACT `42` frames, `[6, 35]`** | Sustained reaction / mood |
| `error` | `30` frames, `[0, 29]` | Tool failure reaction (`X X` eyes) |
| `canceled` | `30` frames, `[0, 29]` | User/tool interrupt reaction |
| `tired` | `30` frames, `[0, 29]` | Heavy drowsy state |
| `closed` | `30` frames, `[0, 29]` | Quota sleep / idle timeout (`Zzz`) |

Every frame MUST be `150 × 120` px (`w: 150, h: 120`, `cols <= 10`).

---

## 2. Inspecting Reference Artwork (`art/`)

When adapting concept art (like `art/base.gif` or `art/V2.png`) into a crisp sprite:

1. **Measure the source pixel grid with `cairo`:**
   Load the PNG via `cairo.ImageSurface.create_from_png(...)` and scan horizontal/vertical color transitions around the hero sprite and eyes to recover the exact coarse pixel step (`step_px`) and extract an ASCII pixel map of silhouette, arms, legs, beanie, and props.
2. **Match Atom's viewport scale (`150 × 120`):**
   - Ground the feet baseline around `y ≈ 106–107` (leaving ~13 px bottom shadow margin and ~40 px headroom above the character for overhead props, jumps, and the typing wave bar).
   - Pick a clean integer pixel unit (`U = 2` native px gives a `32 × 32` coarse grid -> `64 × 64` px sprite, matching `atom`'s `~56 px` body width with razor-sharp `ANTIALIAS_NONE` / `FILTER_NEAREST` edges).
3. **Inspect cropped key-state panels up close:**
   Crop individual state panels (e.g. `TYPING`, `ANGRY`, `THINKING`, `DANCE`) and check exact proportions: head tilt vs. grounded feet, arm nub thickness (avoid thin 1-cell pointy tips), laptop perspective, and whether the body stays blue in signature panels (e.g. V2 `angry` keeps a bright blue body with fiery orange aura + spiky pom-pom).

---

## 3. Runtime Shader & Eye-Tilt Compatibility (`atom_inject.js`)

At runtime, sustained turn moods (`angry`, `sad`) recolor active working sprites in JavaScript without shipping separate mood sheets for every state:

1. **Body Blue HSV Window (`recolour()`):**
   - `atom_inject.js` shifts ONLY pixels matching **`196° <= h <= 226°` and `s > 0.35`**.
   - **Rule:** Keep all body/arm/leg blues & blue outlines strictly inside **`h ∈ [197°..220°], s > 0.70`**. Notice vibrant cyan `(45, 197, 247)` sits at `h = 194.8°` (just outside!) — adjust slightly to `(40, 186, 248)` (`h = 197.8°`) so runtime tinting catches the whole body cleanly.
   - **Rule for Beanies/Accessories:** Keep every non-body pixel (rainbow beanie aqua/cyan stripes, pom-pom, eyes, pastel sparkles) strictly **outside** `h ∈ [196°..226°]` (for example aqua `(62, 224, 236)` at `h = 184.1°`, periwinkle `(146, 148, 251)` at `h = 238.7°`) so runtime mood tinting leaves rainbow stripes untouched.
2. **Eye-Tilt Detection (`tiltMoodEyes()`):**
   - On neutral upright states (`idle`, `working`, `listening`, `running`, etc.), `tiltMoodEyes()` scans dark pixels (`r,g,b < 35, a > 200`) inside **`x ∈ [50..104]`, `y ∈ [58..87]`** with eye run size **`w, h ∈ [4..10]`**, horizontal center spacing **`dx ∈ [14..32]`**, and vertical delta **`dy <= 3`**.
   - Keep upright neutral eyes `3×3` coarse (`6×6 px`) with dark core inside those bounds.

---

## 4. Writing the Renderer & Wiring `tools/render_all.py`

1. Create `tools/render_<skin>.py` exporting `build_renderers(RA)` returning a dict of all 19 callables `() -> (frames, loop[, frame_ms])`.
2. **Reuse Atom's Electron System:**
   - Use `tools.render_gemini_typing.ELECTRONS` (the 5 Gemini colors) scaled `0.5×` onto `150 × 120` with rounded pixel blobs (`3×3` dot, `5×5` plus, `7×7` & `9×9` rounded blobs) + trailing squares, depth-sorted behind/in front of the sprite.
   - In `typing`, morph smoothly between 3D orbits and the 5-dot horizontal loading wave bar (`R.loading_bar_score()`).
   - Avoid smooth `cairo.RadialGradient` fills when pixelated/quantized concentric rings give authentic pixel aesthetics and keep lossless `.webp` files small (`~4–30 KB` instead of `200+ KB`).
3. Register the skin in `tools/render_all.py`:
   - Add `<skin-id>` to `SKIN_META`, `--skin` CLI choices, and `skin_ids` for `--skin all`.
   - Call `save_sheet(name, frames, loop, frame_ms=frame_ms, out_dir=out_dir)`.
4. Update `tests/test_atom_launch.py` (`test_generated_assets_have_valid_loop_metadata`) to include `<skin-id>`.

---

## 5. Build, Visual Proof & Verification

```bash
# 1. Generate all 19 sheets + skin.json
python3 tools/render_all.py --skin <skin-id>

# 2. Visually verify a dark-background 19-state contact sheet + runtime mood simulation
#    and compare Row 1 directly against your reference art & assets/atom/.

# 3. Run every repository check before finishing (the same list as AGENTS.md)
python3 -m py_compile atom_hook.py atom_launch.py atom_status.py atom_cli_setup.py tools/render_all.py tools/render_gemini_typing.py tools/render_idle.py tools/render_moodboard.py tools/make_sprite.py tools/trigger_state.py tools/render_gallery.py tools/render_swarm_showcase.py tools/render_<skin>.py
bash -n install.sh tools/build_assets.sh packaging/aur/PKGBUILD packaging/aur/antigravity-atom-git.install
python3 -c 'import atom_launch, subprocess; s=atom_launch.build_bootstrap_script(); assert len(s) < 36000; subprocess.run(["node", "--check", "-"], input=s, text=True, check=True); l=atom_launch.build_lab_script(); subprocess.run(["node", "--check", "-"], input=l, text=True, check=True)'
python3 -m unittest discover -s tests -v
node --test tests/test_atom_inject.mjs
```

---

## 6. Try it and open a pull request

- Preview it in the app: quit Antigravity, reopen it through Atom's launcher, right-click Atom → **Atom Lab** and pick your skin.
- Preview it in the CLI: `python3 atom_status.py --demo --skin <skin-id>`.
- Open a pull request against the `testing` branch with the sheets, `skin.json`, your `tools/render_<skin>.py` and a GIF or screenshot of a few states. Say how you'd like to be credited.
