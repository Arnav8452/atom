#!/usr/bin/env python3
"""Trigger or preview any Atom mascot state (and mood combinations).

Usage:
  python3 tools/trigger_state.py angry
  python3 tools/trigger_state.py angry --mood             # angry thinking mood until idle
  python3 tools/trigger_state.py typing --mood angry      # live angry typing in Antigravity
  python3 tools/trigger_state.py thinking --mood sad      # live sad thinking in Antigravity
  python3 tools/trigger_state.py --tour                   # cycle through all 19 states
  python3 tools/trigger_state.py --tour --mood angry      # cycle all work states in angry mood
  python3 tools/trigger_state.py --tour-all               # normal -> angry work -> sad work
  python3 tools/trigger_state.py --gallery                # open browser grid of all 19 states x moods
  python3 tools/trigger_state.py --limit gemini-3-pro     # simulate 5h/weekly limit sleep
  python3 tools/trigger_state.py --clear-limit gemini-3-pro
  python3 tools/trigger_state.py --model carbon           # switch active model outfit (v2-wardrobe)
  python3 tools/trigger_state.py --list                   # list all 19 supported states

Writes directly to ~/.antigravity-atom (or ATOM_HOME) and sends a wakeup ping
over notify.sock / notify.port so Atom reacts instantaneously.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import sys
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import atom_hook  # noqa: E402
import atom_launch  # noqa: E402

WORK_STATES = ("thinking", "working", "exploring", "typing", "running", "delegating", "asking")


def trigger(state: str, conv_id: str = "preview", mood: str | None = None) -> None:
    now = time.time()
    home = Path(atom_hook.HOME)
    resolved_mood = state if (mood == "self" and state in atom_launch.SUSTAINED_MOODS) else mood
    if resolved_mood == "none":
        resolved_mood = None

    if mood == "self" and state in atom_launch.SUSTAINED_MOODS:
        atom_hook.write_json(
            str(home / "convs" / f"{conv_id}.json"),
            {"state": "thinking", "mood": state, "ts": now},
        )
    elif state == "closed":
        old = now - (atom_launch.SLEEP_AFTER_SEC + 30)
        for p in (home / "convs").glob("*.json"):
            atom_hook.write_json(str(p), {"state": "idle", "ts": old})
        atom_hook.write_json(str(home / "convs" / f"{conv_id}.json"), {"state": "idle", "ts": old})
        atom_hook.write_json(str(home / "emotion.json"), {"emotion": "none", "ts": old})
    elif state in atom_launch.BASE_STATES:
        data: dict[str, object] = {"state": state, "ts": now}
        if resolved_mood in atom_launch.SUSTAINED_MOODS:
            data["mood"] = resolved_mood
        atom_hook.write_json(str(home / "convs" / f"{conv_id}.json"), data)
    elif state in atom_launch.REACTIONS:
        atom_hook.write_json(str(home / "emotion.json"), {"emotion": state, "ts": now})
    else:
        raise SystemExit(f"Unknown state {state!r}. Valid: {', '.join(atom_launch.STATES)}")
    atom_hook.notify_launcher()
    suffix = f" (mood: {resolved_mood})" if resolved_mood in atom_launch.SUSTAINED_MOODS else ""
    print(f"[atom] triggered: {state}{suffix}")


def set_limit(model: str, limited: bool) -> None:
    atom_hook.update_model_limits(atom_hook.HOME, model, limited, time.time())
    atom_hook.notify_launcher()
    verb = "set" if limited else "cleared"
    print(f"[atom] limit {verb}: {model}")


def set_model(model: str) -> None:
    atom_hook.update_model_limits(atom_hook.HOME, model, None, time.time())
    atom_hook.notify_launcher()
    print(f"[atom] model: {model}")


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


def serve_gallery(port: int = 0, open_browser: bool = True) -> None:
    handler = functools.partial(_QuietHandler, directory=str(ROOT))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    actual_port = srv.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/tools/preview.html"
    print(f"[atom] gallery running at {url} (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[atom] gallery stopped")
    finally:
        srv.server_close()


def set_swarm(count: int, conv_id: str = "preview", models: list[str] | None = None) -> None:
    now = time.time()
    home = Path(atom_hook.HOME)
    convs = home / "convs"
    for old in convs.glob("swarm-worker-*.json"):
        old.unlink(missing_ok=True)
    if count <= 0:
        atom_hook.write_json(str(convs / f"{conv_id}.json"), {"state": "idle", "ts": now})
        atom_hook.notify_launcher()
        print("[atom] swarm cleared")
        return
    atom_hook.write_json(
        str(convs / f"{conv_id}.json"),
        {"state": "delegating", "ts": now, "delegatedTs": now, "firstBusyTs": now},
    )
    states = ("thinking", "exploring", "typing", "running", "working")
    default_models = ("gemini-4-hydrogen-high", "claude-sonnet-4.5", "gemini-3-pro", "orchestrator")
    use_models = models if models else list(default_models)
    for idx in range(1, count + 1):
        atom_hook.write_json(
            str(convs / f"swarm-worker-{idx}.json"),
            {
                "state": states[(idx - 1) % len(states)],
                "ts": now,
                "firstBusyTs": now + idx * 0.01,
                "parent": conv_id,
                "model": use_models[(idx - 1) % len(use_models)],
            },
        )
    atom_hook.notify_launcher()
    print(f"[atom] swarm triggered: {count} worker(s)")


def send_swarm_msg(sender: str, recipient: str, conv_id: str = "preview") -> None:
    now = time.time()
    home = Path(atom_hook.HOME)
    convs = home / "convs"
    safe_conv = atom_hook._sanitize_conv_id(conv_id) or "preview"
    src_file = safe_conv if sender == "main" else atom_hook._sanitize_conv_id(sender)
    dst_id = safe_conv if recipient == "main" else atom_hook._sanitize_conv_id(recipient)
    if not src_file or not dst_id:
        raise SystemExit("[atom] invalid sender/recipient id")
    p = convs / f"{src_file}.json"
    data = atom_launch.read_json(p) if p.is_file() else {}
    if not isinstance(data, dict):
        data = {}
    data["state"] = data.get("state") or ("delegating" if sender == "main" else "working")
    data["ts"] = now
    if sender == "main" and "delegatedTs" not in data:
        data["delegatedTs"] = now
    data["msgTo"] = dst_id
    data["msgTs"] = now
    atom_hook.write_json(str(p), data)
    atom_hook.notify_launcher()
    print(f"[atom] swarm msg: {sender} -> {recipient}")


def _run_steps(steps: list[tuple[str, str | None]], conv_id: str, delay: float) -> None:
    for st, md in steps:
        trigger(st, conv_id, mood=md)
        time.sleep(delay)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("state", nargs="?", help="State name to trigger")
    ap.add_argument("--conv", default="preview", help="Conversation file name to update")
    ap.add_argument(
        "--mood",
        nargs="?",
        const="self",
        choices=("self", "angry", "sad", "none"),
        help="Attach angry/sad turn mood (e.g. --mood angry, or --mood on angry/sad)",
    )
    ap.add_argument("--list", action="store_true", help="List all supported states")
    ap.add_argument("--tour", action="store_true", help="Cycle through states for live visual inspection")
    ap.add_argument("--tour-all", action="store_true", help="Cycle normal states, angry work states, and sad work states")
    ap.add_argument("--gallery", action="store_true", help="Serve interactive browser gallery of all 19 states x moods")
    ap.add_argument("--port", type=int, default=0, help="Port for --gallery (default: random free port)")
    ap.add_argument("--no-open", action="store_true", help="Do not open web browser automatically with --gallery")
    ap.add_argument("--limit", help="Simulate 5h/weekly quota limit reached on MODEL (puts Atom to sleep)")
    ap.add_argument("--clear-limit", help="Clear simulated quota limit for MODEL")
    ap.add_argument("--model", help="Set active Antigravity model name (updates live wardrobe outfit)")
    ap.add_argument("--swarm", type=int, help="Simulate N active swarm/subagent workers (0 clears)")
    ap.add_argument("--models", help="Comma-separated model names for --swarm workers")
    ap.add_argument("--msg", nargs=2, metavar=("FROM", "TO"), help="Simulate a message between 'main' and/or 'swarm-worker-N'")
    ap.add_argument("--delay", type=float, default=2.5, help="Seconds per state during --tour/--tour-all")
    args = ap.parse_args()

    if args.list:
        print("Base states:", ", ".join(atom_launch.BASE_STATES))
        print("Reactions:  ", ", ".join(sorted(atom_launch.REACTIONS)))
        return

    if args.model:
        set_model(args.model)
        if not (args.state or args.tour or args.tour_all or args.limit or args.clear_limit or args.swarm is not None or args.msg or args.gallery):
            return

    if args.limit:
        set_limit(args.limit, True)
        return

    if args.clear_limit:
        set_limit(args.clear_limit, False)
        return

    if args.swarm is not None:
        models = [m.strip() for m in args.models.split(",") if m.strip()] if args.models else None
        set_swarm(args.swarm, args.conv, models=models)
        return

    if args.msg:
        send_swarm_msg(args.msg[0], args.msg[1], args.conv)
        return

    if args.gallery:
        serve_gallery(port=args.port, open_browser=not args.no_open)
        return

    normal_tour: list[tuple[str, str | None]] = [
        (st, None)
        for st in (
            "idle", "thinking", "working", "exploring", "typing", "running",
            "delegating", "asking", "watching", "dance", "done", "happy", "sad",
            "angry", "error", "canceled", "tired", "idle",
        )
    ]

    if args.tour_all:
        steps = (
            normal_tour[:-1]
            + [(st, "angry") for st in WORK_STATES]
            + [(st, "sad") for st in WORK_STATES]
            + [("idle", None)]
        )
        _run_steps(steps, args.conv, args.delay)
        return

    if args.tour:
        if args.mood in atom_launch.SUSTAINED_MOODS:
            steps = [(st, args.mood) for st in WORK_STATES] + [("idle", None)]
        else:
            steps = normal_tour
        _run_steps(steps, args.conv, args.delay)
        return

    if not args.state:
        ap.error("Provide a state name, --tour, --tour-all, --gallery, or --list")
    trigger(args.state, args.conv, mood=args.mood)


if __name__ == "__main__":
    main()
