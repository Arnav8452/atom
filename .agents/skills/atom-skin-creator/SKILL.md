---
name: atom-skin-creator
description: >-
  Interactive end-to-end workflow to design, animate, preview, validate, and
  prepare a custom Atom mascot skin for contribution. Use when the user gives
  a skin idea or asks to design or update Atom animations across states.
---

# Atom Skin Creator

Use [skin_pipeline.py](./scripts/skin_pipeline.py) to take a skin idea from design confirmation to a PR-ready `assets/<skin-id>/` pack.

**Token-efficiency rule:** Do all visual iteration strictly on PNGs + `preview`. **Never** run `build`, `check --pr`, `clean`, `verify`, or edit `tests/` until the user confirms the animations are final.

## Base Model Reference

Keep Atom's cute underlying silhouette and proportions consistent while changing clothing, accessories, colours, and props freely. **Atom signature rule** ([MAKING_SKINS.md](../../../MAKING_SKINS.md)): every skin must still feel like Atom by keeping at least one signature—**Atom's simple dark pixel eyes**, **Atom's 5 orbiting electrons**, or **Atom's rainbow beanie** (with or without pom-pom).
- **Visual & anatomy:** [art/V2.png](../../../art/V2.png), `assets/v2/`, and [tools/render_v2.py](../../../tools/render_v2.py) (`150×120`, `U=2`, anchor `cx=75, foot_y=107`, `_TORSO_ROWS`, `_arm_cells`, `_build_v2_cells`, `_build_v2_sitting_cells`).
- **Outfit layering:** [tools/render_v2_wardrobe.py](../../../tools/render_v2_wardrobe.py) (`back`/`base`/`front`/`head` layers, with `limbs` auto-extracted from `V2`).

## Exact Process

### Phase 1 — Setup (Once)
1. **Confirm design & wait for approval:** Confirm `<skin-id>`, `name`, `tagline`, `accent` hex, chosen **Atom signature** (eyes, 5 electrons, or rainbow beanie), state scope (all [19 states](./references/states-spec.md) for a PR, or starter subset + any `variants`), outfit/prop plan, `angry`/`sad` mood tinting vs. custom art, and frame size (`150×120`, `cols <= 10`, explicit `loop: [lo, hi]`, plus exact `dance`/`sad`/`angry` counts for PRs; local-only skins can use custom timing).
2. **Scaffold workspace:**
   ```bash
   python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py init <skin-id> --name "..." --tagline "..." --accent "#..."
   ```

### Phase 2 — Fast Creative Iteration Loop (Changes Only, Zero PR Work)
3. **Generate initial PNGs & open moving preview:**
   - Write transparent RGBA PNGs to `.atom-skin-work/<skin-id>/frames/<state>/000.png, ...` (optional `state.json` for `durations`/`loop`; ensure `typing` transitions smoothly with `idle`).
   - **Grid GIF loop note:** `preview.gif` runs all states on one shared clock (capped at `5000 ms` for mixed durations), so make each state's total duration evenly divide the longest state (`<= 5000 ms`) to prevent mid-loop cutoffs in the grid, or inspect per-state `previews/<state>.gif`.
   - Generate `preview.html` + `preview.gif` and open/show the moving animations:
     ```bash
     python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py preview .atom-skin-work/<skin-id> --open
     ```
4. **Iterate cheaply on user feedback:**
   - Only update the PNGs for the state(s) the user asked to change.
   - Re-run `preview` scoped to those states (updates `preview.html` in place and writes fast `previews/<state>.gif` without rebuilding WebPs or running CI):
     ```bash
     python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py preview .atom-skin-work/<skin-id> --states <changed,states>
     ```
   - Show the updated GIF(s) (pass `--variant <name>` when editing a non-default variant, or have the user refresh `preview.html`) and repeat until the user confirms the animations are final.

### Phase 3 — Finalize & PR Readiness (Once at the Very End)
5. **Show final full animation, build WebPs, check PR readiness, clean & verify:**
   ```bash
   python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py preview .atom-skin-work/<skin-id>
   uv run --with pillow python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py build .atom-skin-work/<skin-id> --clean-out
   python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py check assets/<skin-id> --pr
   python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py clean .atom-skin-work/<skin-id>
   ```
   - Show the final `preview.gif` / `preview.html` if any final tweaks were made.
   - If upstreaming a repo PR:
     - Ensure PR CI invariants pass (`150×120`, `cols <= 10`, explicit `loop: [lo, hi]`, exact `dance` `40` frames `[5, 34]` at `65 ms`, exact `sad`/`angry` `42` frames `[6, 35]`).
     - Update `tests/test_atom_launch.py` (`load_skin_names`, `load_skin_catalog`, `asset_dirs`)—never edit `art/`, and only touch `README.md` if states, CLI flags, or install steps change.
     - Run:
       ```bash
       python3 .agents/skills/atom-skin-creator/scripts/skin_pipeline.py verify
       ```
     - Open the PR against the **`testing`** branch (NOT `main`), include a preview GIF/screenshot of a few states, and note how the contributor wants to be credited in the PR description.

## Engine Notes (Opt-In)

- `recolour()` only tints HSV **`h ∈ [196°, 226°], s > 0.35`**; other colours stay untouched.
- `tiltMoodEyes()` scans `x ∈ [50, 104), y ∈ [58, 87)` on non-reaction, non-`closed` sheets (`>= 104×87`) for dark (`r,g,b < 35`) `4–10 px` pairs (`dx ∈ [12, 32]`, `dy <= 5`) and requires an opaque eye-bridge pixel (`alpha > 200` at midpoint `((L.x1+R.x0)>>1, L.y0+1)`, else tilting silently skips)—keep non-eye darks there `>= 42`.
- **Swarm mini-atoms (`atom_swarm.js`):** Sprites split horizontally at `y = 80%` (`y = 96` on `150×120`) for walking legs and render at `0.44×` scale; keep silhouettes readable small and avoid wide coats/props below `y = 96` that shouldn't shear.
- **Atom Lab / Gallery / CLI:** Atom Lab previews `idle` at rest and `dance` on hover; the site gallery auto-builds from `assets/<skin-id>/` on `main` via `tools/render_gallery.py`; Antigravity CLI (`atom_status.py`) uses its own built-in pixel grids and falls back to `v2` for unlisted skins.
