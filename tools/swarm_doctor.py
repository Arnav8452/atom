#!/usr/bin/env python3
"""Explain why Atom does or doesn't show a swarm (run while a swarm is going).

    python3 tools/swarm_doctor.py [path/to/installed/plugin]

Checks, in the order the launcher needs them: the installed plugin, the hook's
conversation records, Antigravity's brain folder, each recent swarm's roster
and board, and finally what the launcher's own swarm detection returns. Uses
the installed plugin's atom_launch.py (the code that is actually running).

Prints no prompts, briefs, board text or workspace paths: only ids, member
names, models, states and file ages, so the output is safe to paste.
"""
from __future__ import annotations

import json
import os
import platform
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
RECENT_SEC = 3 * 3600


def age(ts: float) -> str:
    s = time.time() - ts
    return f"{s:.0f}s ago" if s < 120 else (f"{s / 60:.0f}m ago" if s < 7200 else f"{s / 3600:.1f}h ago")


def read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return exc


def main() -> int:
    home_dir = Path.home()
    plugin = Path(sys.argv[1]) if len(sys.argv) > 1 else home_dir / ".gemini" / "config" / "plugins" / "atom"
    src = plugin if (plugin / "atom_launch.py").is_file() else REPO
    print(f"OS: {platform.system()} {platform.release()}  Python {platform.python_version()}")
    print(f"plugin: {plugin} ({'symlink -> ' + str(plugin.resolve()) if plugin.is_symlink() else 'folder'})")
    manifest = read_json(src / "plugin.json")
    print(f"code used: {src}  version {manifest.get('version') if isinstance(manifest, dict) else manifest}")
    print(f"atom_swarm.js present: {(src / 'atom_swarm.js').is_file()}")

    sys.path.insert(0, str(src))
    import atom_launch as L  # noqa: E402

    atom_home = Path(L.HOME)
    print(f"\nATOM_HOME: {atom_home}")
    log = atom_home / "launcher.log"
    if log.is_file():
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        starts = [ln for ln in lines if "launcher started" in ln]
        print(f"last launcher start: {starts[-1] if starts else 'none in log'}")
        for ln in lines[-6:]:
            print(f"  log| {ln[:160]}")
    else:
        print("launcher.log missing: the launcher never ran with this ATOM_HOME")

    convs = sorted((atom_home / "convs").glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    print(f"\nhook conversation records: {len(convs)}")
    recent = []
    for p in convs[:8]:
        d = read_json(p)
        if not isinstance(d, dict):
            print(f"  {p.stem}: unreadable ({d})")
            continue
        ts = float(d.get("ts") or 0)
        print(f"  {p.stem}: state={d.get('state')} {age(ts)} delegatedTs={'yes' if d.get('delegatedTs') else 'no'} model={d.get('model')}")
        if time.time() - ts < RECENT_SEC:
            recent.append(p.stem)
    if not convs:
        print("  none: the hook isn't running (check hooks.json and that Python runs from the hook)")

    reader = L.StateReader()
    brain = Path(reader.brain_dir)
    print(f"\nbrain folder the launcher reads: {brain}  exists={brain.is_dir()}")
    gemini = home_dir / ".gemini"
    others = [p for p in gemini.glob("*/brain") if p.is_dir() and p.resolve() != brain.resolve()]
    for o in others:
        newest = max((d.stat().st_mtime for d in o.iterdir() if d.is_dir()), default=0)
        print(f"  another brain folder: {o} (newest conversation {age(newest) if newest else 'n/a'})")

    print("\nswarms in recent conversations:")
    found = False
    swarm_dirs = sorted(brain.glob("*/.system_generated/swarm"), key=lambda p: p.stat().st_mtime, reverse=True)[:5]
    for sd in swarm_dirs:
        cid = sd.parent.parent.name
        files = {p.name: p.stat() for p in sd.iterdir() if p.is_file()}
        print(f"  {cid} (hook record: {'yes, recent' if cid in recent else 'yes, old' if (atom_home / 'convs' / (cid + '.json')).is_file() else 'NO'})")
        print(f"    files: {', '.join(f'{n} ({age(s.st_mtime)})' for n, s in sorted(files.items()))}")
        anchor = read_json(sd / "swarm.json")
        if isinstance(anchor, dict):
            print(f"    swarm.json: backend={anchor.get('backend')} version={anchor.get('version')}")
        m = read_json(sd / "members.json")
        if not isinstance(m, dict) or not isinstance(m.get("members"), dict):
            print(f"    members.json: missing or unreadable ({m})")
            continue
        found = True
        for name, info in m["members"].items():
            if isinstance(info, dict):
                keep = ("role", "phase", "desired_state", "wake_mode", "killed", "applied_model", "model")
                print(f"    - {name}: " + ", ".join(f"{k}={info.get(k)}" for k in keep if k in info))
    if not swarm_dirs:
        print("  no swarm folders in this brain folder")

    reader.started = 0.0  # as if the launcher had been running all along
    info = reader.swarm_info(force=True)
    print(f"\nlauncher swarm detection right now: {info['count']} worker(s)")
    for w in info["workers"]:
        print(f"  - {w['id']}: state={w['state']} outfit={w.get('variant')}")
    if info["count"] == 0:
        why = []
        if not convs:
            why.append("no hook records")
        elif not recent:
            why.append("no hook record in the last 3h: the hook isn't firing for this app")
        if not found:
            why.append("no readable members.json in the brain folder above")
        else:
            why.append("roster or hook record older than 20 min, or every worker killed/finished")
        print("  likely: " + "; ".join(why))
    return 0


if __name__ == "__main__":
    sys.exit(main())
