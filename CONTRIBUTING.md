# Contributing to Atom

Thanks for helping improve **Atom**! Bug reports, performance improvements, packaging fixes, new animations, and extra skins are all welcome. To make a skin, start with [MAKING_SKINS.md](MAKING_SKINS.md).

## Development Setup

No third-party packages are needed to run Atom or its test suites (only **Python 3** and **Node.js** for running `tests/test_atom_inject.mjs`).

```bash
git clone https://github.com/Arnav8452/atom.git atom
cd atom
```

If you want to modify or regenerate the rendered WebP sprite sheets or showcase GIF under `assets/`, install **cairo** (`pycairo`) and **ffmpeg** (`tools/build_assets.sh` / `tools/render_moodboard.py`), or Pillow for custom artwork (`tools/make_sprite.py`).

## Coding & Architecture Rules

Please keep these invariants intact (also summarized in [`AGENTS.md`](.agents/rules/AGENTS.md)):

1. **Stdlib-only runtime:** Keep `atom_hook.py`, `atom_launch.py`, `install.sh`, and `install.ps1` free of external packages.
2. **Hook safety (`atom_hook.py`):** Must execute cleanly under `python3 -S -I`, always exit `0`, never print anything to `stdout` on `PreToolUse`, and write `{}` on other hook events.
3. **Lightweight bootstrap (`atom_inject.js`):** Keep `atom_launch.build_bootstrap_script()` under `atom_launch.BOOTSTRAP_MAX_BYTES` (40,000 bytes) with zero embedded sprites or CSP-violating `<img src="data:...">` URLs. The bootstrap runs on every page load in every Antigravity window, so put on-demand features in `atom_lab.js` or `atom_swarm.js` instead. The comment on `BOOTSTRAP_MAX_BYTES` explains the budget.
4. **Localhost-only & privacy:** Never add telemetry, outbound network requests, or prompt logging to `~/.antigravity-atom`.
5. **Preserve original artwork:** Never delete or overwrite reference files in `art/`.

## Running Tests & Checks

Run the full check suite locally before submitting a pull request:

```bash
python3 -m py_compile atom_hook.py atom_launch.py tools/render_all.py tools/render_gemini_typing.py tools/render_idle.py tools/render_moodboard.py tools/make_sprite.py tools/trigger_state.py
bash -n install.sh tools/build_assets.sh packaging/aur/PKGBUILD packaging/aur/antigravity-atom-git.install
python3 -c 'import atom_launch, subprocess; s=atom_launch.build_bootstrap_script(); n=len(s.encode()); print(n); assert n < atom_launch.BOOTSTRAP_MAX_BYTES; subprocess.run(["node", "--check", "-"], input=s, text=True, check=True)'
python3 -m unittest discover -s tests -v
node --test tests/test_atom_inject.mjs
```

## Branches

- **`main`** is what users get: the installers, `agy plugin install` and the website all use it.
- **`testing`** is where pull requests land. Changes are tried there for a while, then `testing` is merged into `main` as a release.

Please open pull requests against **`testing`**. Only urgent fixes for a bug in a release go straight to `main`.

## Pull Request Checklist

- Target the `testing` branch.
- Add or update unit tests in `tests/` matching your behavior change.
- Update `README.md` if you add or change user-facing states, CLI flags, or install steps.
- If changing sprite sheets, regenerate them with `./tools/build_assets.sh` and inspect visually.
- Fill out the PR template clearly (and link any related issue).

## Fan Art

Drawn, painted or pixelled Atom? It can go in the website gallery, credited to you.

1. Add the image to `art/fan/` (PNG, JPEG, WebP or GIF; animated GIFs up to 2.5 MB).
2. Add an entry to the `art` list in `site/gallery.json`:

   ```json
   {"file": "art/fan/your-atom.png", "title": "Atom at the beach", "kind": "fan", "by": "Your Name", "link": "https://your.site"}
   ```

   `link` is optional and must start with `https://`. If you made the image with an AI tool, use `"kind": "ai"` so it's labelled honestly.
3. Only submit work you made and are happy to share under the project's MIT license.

Not comfortable with a pull request? [Open an issue](https://github.com/Arnav8452/atom/issues/new?title=Fan%20art%3A%20) with the image attached and how you'd like to be credited.

Preview the gallery locally (needs Pillow): `python3 tools/render_gallery.py --out _site/gallery`, then copy `site/index.html` into `_site/` and open it.

## Security Issues

Do **not** report security vulnerabilities in public issues. See [`SECURITY.md`](SECURITY.md).
