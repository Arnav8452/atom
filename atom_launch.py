#!/usr/bin/env python3
"""Start the Antigravity app with Atom on its prompt bar.

Antigravity has no extension point for the chat UI, so this launcher starts
the app itself with Chromium's --remote-debugging-pipe: a DevTools channel on
two inherited file descriptors (3 and 4) that only this process holds, so no
TCP port is opened that other local programs could reach. On Windows the two
pipe handles are handed over the way the C runtime expects (STARTUPINFO
lpReserved2). ATOM_WIN_DEVTOOLS=port falls back to the older loopback
--remote-debugging-port, which any local process can connect to.
Over the channel, it:

  * finds the app's main window (the hub page served by the local language
    server) and adds atom_inject.js to it, re-adding it on every reload;
  * watches the state written by atom_hook.py and tells the page about it.

The app's lifetime is unchanged: this exits when the app does, with its exit
code. Arguments (e.g. antigravity:// deep links) are passed straight through.
If Antigravity is already running, the new instance hands the arguments to it
and exits, and so does this.

stdlib only. Usage: atom_launch.py [antigravity args...]
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import select
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable

if os.name == "nt":
    import msvcrt
    fcntl = None
else:
    import fcntl
    msvcrt = None

ROOT = Path(__file__).resolve().parent
HOME = Path(os.environ.get("ATOM_HOME") or Path.home() / ".antigravity-atom")
BASE_STATES = (
    "idle",
    "thinking",
    "typing",
    "working",
    "exploring",
    "running",
    "delegating",
    "asking",
    "listening",
    "watching",
    "closed",
)
REACTIONS = {"happy", "sad", "angry", "error", "canceled", "tired", "done", "dance"}
SUSTAINED_MOODS = {"angry", "sad"}
STATES = (*BASE_STATES, *sorted(REACTIONS))
BUSY_STATES = {"thinking", "typing", "working", "exploring", "running", "delegating", "asking"}
SHORT_STALE_STATES = {"typing", "exploring", "asking"}
CORE_STATES = ("idle", "listening")
PRELOAD_ORDER = (
    "thinking",
    "closed",
    "dance",
    "typing",
    "working",
    "exploring",
    "running",
    "angry",
    "sad",
    "done",
    "happy",
    "watching",
    "delegating",
    "asking",
    "error",
    "canceled",
    "tired",
)

POLL_SEC = 0.5
RESYNC_SEC = 1.0
PRELOAD_INTERVAL_SEC = 0.4
SLEEP_AFTER_SEC = 300       # nothing happening for 5 min -> closed
TYPING_STALE_SEC = 180      # typing/reading/asking stuck this long -> ignored
THINKING_STALE_SEC = 20 * 60
PRUNE_AFTER_SEC = 24 * 3600
MTIME_GUARD_SEC = 0.05
FIRST_RUN_SKIN = "v2"  # skin shown until the user picks one (must match FIRST_SKIN in atom_inject.js)
# Size budget, in UTF-8 bytes, for build_bootstrap_script() (compacted atom_inject.js).
# The bootstrap is registered with Page.addScriptToEvaluateOnNewDocument, so Chromium
# parses and runs it on every page load in every Antigravity window, before the page's
# own scripts, even on pages where Atom never mounts. It also goes out again over CDP
# on every attach and reload. Keeping it small keeps that per-page cost negligible,
# and it catches sprites or base64 data inlined by mistake: those must stay lazy
# (__loadState / __loadSkin), and anything on demand belongs in atom_lab.js or
# atom_swarm.js, which are only sent when needed. It is the project's own budget, not
# a Chromium or Antigravity limit: raise it deliberately when a feature needs the room.
# 36,000 -> 40,000 for the size sliders (PR #18).
BOOTSTRAP_MAX_BYTES = 40_000
HUB_URL = re.compile(r"^https?://(127\.0\.0\.1|localhost):\d+/")
# DevTools discovery is local-only: never route it through a configured
# HTTP proxy (urllib honors HTTP_PROXY by default).
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
SWARM_DAEMON_RE = re.compile(r"^(?:monitor|narrator)(?:-\d+)?$", re.IGNORECASE)
MENTION_RE = re.compile(r"@([a-z0-9][a-z0-9_-]{0,23})")
_EDIT_TOOL_RE = re.compile(r"write_file|edit_file|replace_file_content|multi_replace|patch|delete", re.IGNORECASE)
_RUN_TOOL_RE = re.compile(r"run_command|bash|shell|terminal|\bexec\b", re.IGNORECASE)
_EXPLORE_TOOL_RE = re.compile(r"read_file|view_file|grep|find|list_dir|search_web|browser_|read_board", re.IGNORECASE)
_ASK_TOOL_RE = re.compile(r"ask_question", re.IGNORECASE)


def app_binary() -> str:
    if os.environ.get("ANTIGRAVITY_BIN"):
        return os.environ["ANTIGRAVITY_BIN"]
    if sys.platform == "darwin":
        candidates = (
            "/Applications/Antigravity.app/Contents/MacOS/Antigravity",
            str(Path.home() / "Applications" / "Antigravity.app" / "Contents" / "MacOS" / "Antigravity"),
        )
        for c in candidates:
            if os.path.isfile(c) and os.access(c, os.X_OK):
                return c
        return candidates[0]
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        pf = os.environ.get("ProgramFiles") or r"C:\Program Files"
        candidates = (
            os.path.join(local, "Programs", "Antigravity", "Antigravity.exe"),
            os.path.join(local, "Antigravity", "Antigravity.exe"),
            os.path.join(pf, "Antigravity", "Antigravity.exe"),
        )
        for c in candidates:
            if os.path.isfile(c):
                return c
        for exe in ("antigravity.exe", "antigravity"):
            found = shutil.which(exe)
            if found and os.path.realpath(found) != os.path.realpath(__file__):
                return found
        return candidates[0]
    return _linux_app_binary()


LINUX_APP_NAMES = ("antigravity", "Antigravity")


def _is_app_binary(path: str) -> bool:
    """An executable Antigravity file that isn't Atom's own launcher or a wrapper around it."""
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        return False
    real = os.path.realpath(path)
    if real == os.path.realpath(__file__):
        return False
    try:
        if os.path.getsize(real) < 65536:  # a script, not the Electron binary
            with open(real, "rb") as fh:
                if b"atom_launch" in fh.read():
                    return False
    except OSError:
        return False
    return True


def _desktop_exec_binaries() -> list[str]:
    """Antigravity binaries named in .desktop launchers (finds custom install folders)."""
    home = Path.home()
    data_home = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    data_dirs = [data_home] + [Path(d) for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d]
    found: list[str] = []
    for folder in [d / "applications" for d in data_dirs] + [home / "Desktop"]:
        try:
            entries = sorted(folder.glob("*.desktop"))
        except OSError:
            continue
        for entry in entries:
            if "antigravity" not in entry.name.lower():
                continue
            try:
                text = entry.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "X-Atom-Mascot=true" in text:
                continue
            m = re.search(r"^Exec=(.+)$", text, re.MULTILINE)
            if not m:
                continue
            try:
                tokens = shlex.split(m.group(1))
            except ValueError:
                continue
            while tokens and (tokens[0] == "env" or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0])):
                tokens.pop(0)
            if not tokens or not os.path.basename(tokens[0]).lower().startswith("antigravity"):
                continue
            exe = tokens[0] if os.path.isabs(tokens[0]) else shutil.which(tokens[0])
            if exe:
                found.append(exe)
    return found


def _linux_app_binary() -> str:
    home = Path.home()
    fixed = [
        "/opt/Antigravity/antigravity",
        "/usr/bin/antigravity",
        "/usr/lib/antigravity/antigravity",
        "/usr/share/antigravity/antigravity",
        str(home / ".local" / "bin" / "antigravity"),
    ]
    for candidate in fixed:
        if _is_app_binary(candidate):
            return candidate
    found = shutil.which("antigravity")
    if found and _is_app_binary(found):
        return found
    for candidate in _desktop_exec_binaries():
        if _is_app_binary(candidate):
            return candidate
    # Manually extracted archives: <root>/Antigravity*/antigravity, one level deep.
    roots = [
        "/opt", "/usr/local", "/usr/lib", "/usr/share",
        home / ".local" / "share", home / ".local" / "opt", home / ".local" / "lib", home / ".local",
        home / "opt", home / "Applications", home / "Apps", home / "apps", home / "Programs",
        home / "programs", home / "bin", home, home / "Downloads",
    ]
    for root in roots:
        try:
            dirs = sorted(p for p in Path(root).iterdir() if p.name.lower().startswith("antigravity") and p.is_dir())
        except OSError:
            continue
        for d in dirs:
            for name in LINUX_APP_NAMES:
                candidate = str(d / name)
                if _is_app_binary(candidate):
                    return candidate
    return fixed[0]


EARLY_EXIT_MSG = (
    "Antigravity exited immediately. If it was already running, "
    "fully quit all existing instances and relaunch."
)


LOG_MAX_BYTES = 256 * 1024


def prune_temp_files(home: Path, now: float | None = None) -> int:
    """Remove day-old .*.tmp files a hook left when its watchdog fired mid-write."""
    now = time.time() if now is None else now
    removed = 0
    for folder in (home, home / "convs", home / "cli"):
        try:
            for f in folder.glob(".*.tmp"):
                try:
                    if now - f.stat().st_mtime > PRUNE_AFTER_SEC:
                        f.unlink()
                        removed += 1
                except OSError:
                    pass
        except OSError:
            pass
    return removed


def _log_to_file(msg: str) -> None:
    """Keep a short launcher.log: under pythonw (the desktop shortcut) stderr is gone."""
    try:
        path = HOME / "launcher.log"
        if path.is_file() and path.stat().st_size > LOG_MAX_BYTES:
            path.replace(HOME / "launcher.log.1")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def log(msg: str, color: str = "") -> None:
    _log_to_file(msg)
    if sys.stderr is None:
        return
    if color and sys.stderr.isatty() and not os.environ.get("NO_COLOR"):
        print(f"\033[{color}m[atom] {msg}\033[0m", file=sys.stderr, flush=True)
    else:
        print(f"[atom] {msg}", file=sys.stderr, flush=True)


# --- state ------------------------------------------------------------------

def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


class StateReader:
    def __init__(
        self, home: Path | None = None, assets_dir: Path | None = None, brain_dir: Path | None = None
    ) -> None:
        self.home = home or HOME
        if brain_dir is not None:
            self.brain_dir = brain_dir
        elif home is not None:
            self.brain_dir = home / "brain"
        else:
            env_brain = os.environ.get("ATOM_BRAIN_DIR")
            self.brain_dir = Path(env_brain) if env_brain else (Path.home() / ".gemini" / "antigravity" / "brain")
        self.started = time.time()
        self._wardrobe_variants, self._wardrobe_default = load_skin_variants("v2-wardrobe", assets_dir)
        self._convs_sig: tuple[int, int] | None = None
        self._convs_cache: dict[
            Path,
            tuple[
                tuple[int, int], float, str, str | None, float | None, float | None,
                str | None, str | None, float | None, str | None, float | None,
            ],
        ] = {}
        self._emotion_sig: tuple[int, int] | None = None
        self._emotion_data: dict = {}
        self._limits_sig: tuple[int, int] | None = None
        self._limits_data: dict = {}
        self._swarm_members_cache: dict[Path, tuple[tuple[int, int], dict]] = {}
        self._swarm_board_cache: dict[Path, tuple[tuple[int, int], list[tuple[int, str, list[str], float, bool]]]] = {}
        self._worker_state_cache: dict[Path, tuple[tuple[int, int], str]] = {}

    def _read_cached_json(
        self, path: Path, sig_attr: str, data_attr: str, now: float, force: bool = False
    ) -> dict:
        try:
            st = path.stat()
        except OSError:
            setattr(self, sig_attr, None)
            setattr(self, data_attr, {})
            return {}
        sig = (st.st_mtime_ns, st.st_size)
        if force or sig != getattr(self, sig_attr) or abs(now - st.st_mtime_ns / 1e9) < MTIME_GUARD_SEC:
            setattr(self, data_attr, read_json(path))
            setattr(self, sig_attr, sig)
        return getattr(self, data_attr)

    def _read_emotion(self, now: float, force: bool = False) -> dict:
        return self._read_cached_json(self.home / "emotion.json", "_emotion_sig", "_emotion_data", now, force=force)

    def _read_limits(self, now: float, force: bool = False) -> dict:
        return self._read_cached_json(self.home / "limits.json", "_limits_sig", "_limits_data", now, force=force)

    def _scan_conv_records(
        self, now: float, force: bool = False
    ) -> list[
        tuple[
            Path, float, str, str | None, float | None, float | None,
            str | None, str | None, float | None, str | None, float | None,
        ]
    ]:
        convs_dir = self.home / "convs"
        try:
            st = convs_dir.stat()
        except OSError:
            self._convs_sig = None
            self._convs_cache.clear()
            return []
        dir_sig = (st.st_mtime_ns, st.st_ctime_ns)
        rescan_dir = (
            force
            or dir_sig != self._convs_sig
            or abs(now - st.st_mtime_ns / 1e9) < MTIME_GUARD_SEC
        )
        if rescan_dir:
            self._convs_sig = dir_sig
            paths = list(convs_dir.glob("*.json"))
            seen = set(paths)
            for stale_path in list(self._convs_cache):
                if stale_path not in seen:
                    del self._convs_cache[stale_path]
        else:
            paths = list(self._convs_cache)

        entries: list[
            tuple[
                Path, float, str, str | None, float | None, float | None,
                str | None, str | None, float | None, str | None, float | None,
            ]
        ] = []
        for f in paths:
            try:
                fst = f.stat()
            except OSError:
                self._convs_cache.pop(f, None)
                continue
            fsig = (fst.st_mtime_ns, fst.st_size)
            cached = self._convs_cache.get(f)
            if (
                cached is None
                or force
                or cached[0] != fsig
                or abs(now - fst.st_mtime_ns / 1e9) < MTIME_GUARD_SEC
            ):
                data = read_json(f)
                try:
                    ts = float(data.get("ts", 0))
                except (TypeError, ValueError):
                    ts = 0.0
                state = str(data.get("state") or "")
                raw_mood = data.get("mood")
                mood = raw_mood if raw_mood in SUSTAINED_MOODS else None
                try:
                    delegated_ts = float(data["delegatedTs"]) if data.get("delegatedTs") is not None else None
                except (TypeError, ValueError):
                    delegated_ts = None
                try:
                    first_busy_ts = float(data["firstBusyTs"]) if data.get("firstBusyTs") is not None else None
                except (TypeError, ValueError):
                    first_busy_ts = None
                raw_parent = data.get("parent")
                parent = str(raw_parent).strip() if isinstance(raw_parent, str) and raw_parent.strip() else None
                raw_msg_to = data.get("msgTo")
                msg_to = str(raw_msg_to).strip() if isinstance(raw_msg_to, str) and raw_msg_to.strip() else None
                try:
                    msg_ts = float(data["msgTs"]) if data.get("msgTs") is not None else None
                except (TypeError, ValueError):
                    msg_ts = None
                raw_model = data.get("model")
                model = str(raw_model).strip() if isinstance(raw_model, str) and raw_model.strip() else None
                try:
                    err_ts = float(data["errTs"]) if data.get("errTs") is not None else None
                except (TypeError, ValueError):
                    err_ts = None
                self._convs_cache[f] = (
                    fsig, ts, state, mood, delegated_ts, first_busy_ts, parent, msg_to, msg_ts, model, err_ts
                )
            else:
                _, ts, state, mood, delegated_ts, first_busy_ts, parent, msg_to, msg_ts, model, err_ts = cached
            entries.append((f, ts, state, mood, delegated_ts, first_busy_ts, parent, msg_to, msg_ts, model, err_ts))
        return entries

    def _scan_convs(
        self, now: float, force: bool = False
    ) -> list[tuple[Path, float, str, str | None]]:
        return [(f, ts, st, md) for f, ts, st, md, _, _, _, _, _, _, _ in self._scan_conv_records(now, force=force)]

    def _read_board_tail(
        self, path: Path, now: float, force: bool = False
    ) -> list[tuple[int, str, list[str], float, bool]]:
        try:
            st = path.stat()
        except OSError:
            self._swarm_board_cache.pop(path, None)
            return []
        sig = (st.st_mtime_ns, st.st_size)
        cached = self._swarm_board_cache.get(path)
        if cached is not None and not force and cached[0] == sig and abs(now - st.st_mtime_ns / 1e9) >= MTIME_GUARD_SEC:
            return cached[1]
        entries: list[tuple[int, str, list[str], float, bool]] = []
        try:
            with open(path, "rb") as fh:
                if st.st_size > 16384:
                    fh.seek(st.st_size - 16384)
                    fh.readline()
                raw = fh.read().decode("utf-8", errors="replace")
            for line in raw.splitlines()[-40:]:
                if not line.strip():
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                seq = int(d.get("seq") or 0)
                agent = str(d.get("agent") or "").strip()
                text = str(d.get("text") or "")
                t_str = str(d.get("time") or "").strip()
                try:
                    mts = datetime.strptime(t_str, "%Y-%m-%d %H:%M:%S").timestamp()
                except ValueError:
                    mts = st.st_mtime
                mentions: list[str] = []
                for m in MENTION_RE.findall(text):
                    if m not in mentions:
                        mentions.append(m)
                is_done = agent == "coordinator" and text.lstrip().startswith("[done]")
                entries.append((seq, agent, mentions, mts, is_done))
        except OSError:
            entries = []
        self._swarm_board_cache[path] = (sig, entries)
        return entries

    def _read_worker_transcript_state(self, worker_cid: str, now: float, force: bool = False) -> str:
        if not worker_cid:
            return "working"
        tpath = self.brain_dir / worker_cid / ".system_generated" / "logs" / "transcript.jsonl"
        try:
            st = tpath.stat()
        except OSError:
            self._worker_state_cache.pop(tpath, None)
            return "working"
        sig = (st.st_mtime_ns, st.st_size)
        cached = self._worker_state_cache.get(tpath)
        if cached is not None and not force and cached[0] == sig and abs(now - st.st_mtime_ns / 1e9) >= MTIME_GUARD_SEC:
            return cached[1]
        state = "working"
        try:
            with open(tpath, "rb") as fh:
                if st.st_size > 4096:
                    fh.seek(st.st_size - 4096)
                    fh.readline()
                raw = fh.read().decode("utf-8", errors="replace")
            for line in reversed(raw.splitlines()):
                if not line.strip():
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict) or d.get("type") != "PLANNER_RESPONSE":
                    continue
                tcs = d.get("tool_calls")
                if isinstance(tcs, list) and tcs:
                    tname = str((tcs[-1] or {}).get("name") or "")
                    if _EDIT_TOOL_RE.search(tname):
                        state = "typing"
                    elif _RUN_TOOL_RE.search(tname):
                        state = "running"
                    elif _EXPLORE_TOOL_RE.search(tname):
                        state = "exploring"
                    elif _ASK_TOOL_RE.search(tname):
                        state = "asking"
                    else:
                        state = "working"
                else:
                    state = "thinking"
                break
        except OSError:
            state = "working"
        self._worker_state_cache[tpath] = (sig, state)
        return state

    def _scan_native_swarms(
        self,
        now: float,
        records: list[
            tuple[
                Path, float, str, str | None, float | None, float | None,
                str | None, str | None, float | None, str | None, float | None,
            ]
        ],
        force: bool = False,
    ) -> tuple[
        list[tuple[float, str, str, str | None, str | None, bool]],
        list[tuple[float, str, str, str]],
        set[str],
    ]:
        if not self.brain_dir.is_dir():
            return [], [], set()
        native_workers: list[tuple[float, str, str, str | None, str | None, bool]] = []
        native_msgs: list[tuple[float, str, str, str]] = []
        native_cids: set[str] = set()
        for f, ts, _st, _md, _del, _fb, _p, _mt, _mts, _mdl, _ets in records:
            if ts < self.started or now - ts >= THINKING_STALE_SEC:
                continue
            cid = f.stem
            swarm_dir = self.brain_dir / cid / ".system_generated" / "swarm"
            mpath = swarm_dir / "members.json"
            try:
                mst = mpath.stat()
            except OSError:
                self._swarm_members_cache.pop(mpath, None)
                continue
            if mst.st_mtime < self.started - 5.0 or now - mst.st_mtime >= THINKING_STALE_SEC:
                continue
            msig = (mst.st_mtime_ns, mst.st_size)
            mcached = self._swarm_members_cache.get(mpath)
            if mcached is None or force or mcached[0] != msig or abs(now - mst.st_mtime_ns / 1e9) < MTIME_GUARD_SEC:
                mdata = read_json(mpath)
                self._swarm_members_cache[mpath] = (msig, mdata)
            else:
                mdata = mcached[1]
            members = mdata.get("members") if isinstance(mdata, dict) else None
            if not isinstance(members, dict):
                continue

            board_entries = self._read_board_tail(swarm_dir / "board.jsonl", now, force=force)
            done_seq = max((seq for seq, _ag, ments, _mts, is_done in board_entries if is_done and not ments), default=0)
            active_seq = max(
                (
                    seq for seq, ag, ments, _mts, _is_done in board_entries
                    if (ag != "coordinator" and not SWARM_DAEMON_RE.match(ag)) or (ag == "coordinator" and ments)
                ),
                default=0,
            )
            swarm_done = done_seq > active_seq

            local_workers: list[str] = []
            for idx, (name, info) in enumerate(members.items()):
                if not isinstance(info, dict):
                    continue
                if info.get("role") == "coordinator" or info.get("killed"):
                    continue
                phase = str(info.get("phase") or info.get("desired_state") or "").upper()
                if phase in ("KILLED", "STOPPED"):
                    continue
                if SWARM_DAEMON_RE.match(str(name)):
                    continue
                wake_mode = str(info.get("wake_mode") or "").lower()
                is_working = wake_mode == "working"
                if swarm_done and not is_working:
                    continue
                w_cid = str(info.get("conversation_id") or "").strip()
                if w_cid:
                    native_cids.add(w_cid)
                w_state = self._read_worker_transcript_state(w_cid, now, force=force) if is_working else "watching"
                model = str(info.get("applied_model") or info.get("model") or info.get("desired_model") or "").strip()
                variant = (
                    resolve_model_variant(model, self._wardrobe_variants, self._wardrobe_default)
                    if (model and self._wardrobe_variants)
                    else None
                )
                w_name = str(name)
                local_workers.append(w_name)
                native_workers.append((float(idx), w_name, w_state, None, variant, False))

            if not local_workers:
                continue
            local_set = set(local_workers)
            for seq, ag, ments, mts, _is_done in board_entries:
                if mts < self.started - 1.0 or now - mts >= 6.0 or not ments:
                    continue
                src = "main" if ag == "coordinator" else (ag if ag in local_set else None)
                if not src:
                    continue
                seen_dsts: set[str] = set()
                for rec in ments:
                    if rec == "coordinator":
                        dst = "main"
                    elif rec in local_set:
                        dst = rec
                    else:
                        dst = next((w for w in local_workers if w.startswith(f"{rec}-")), None)
                    if dst and dst != src and dst not in seen_dsts and (src in local_set or dst in local_set):
                        seen_dsts.add(dst)
                        native_msgs.append((mts, f"board:{cid}:{seq}:{src}>{dst}", src, dst))
        return native_workers, native_msgs, native_cids

    def _compute_swarm(
        self,
        now: float,
        records: list[
            tuple[
                Path, float, str, str | None, float | None, float | None,
                str | None, str | None, float | None, str | None, float | None,
            ]
        ],
        force: bool = False,
    ) -> dict:
        native_workers, native_msgs, native_cids = self._scan_native_swarms(now, records, force=force)
        delegators: dict[str, tuple[float, str, float]] = {}
        for f, ts, state, _mood, delegated_ts, _fb, _p, _mt, _mts, _mdl, _ets in records:
            if delegated_ts is not None and delegated_ts >= self.started and now - max(ts, delegated_ts) < PRUNE_AFTER_SEC:
                delegators[f.stem] = (ts, state, max(self.started, delegated_ts))

        workers: list[tuple[float, str, str, str | None, str | None, bool]] = list(native_workers)
        for f, ts, state, mood, _del, first_busy_ts, parent, _mt, _mts, model, err_ts in records:
            if state not in BUSY_STATES or ts < self.started:
                continue
            if now - ts >= THINKING_STALE_SEC:
                continue
            cid = f.stem
            if cid in native_cids:
                continue
            c_first = first_busy_ts if first_busy_ts is not None else ts
            is_worker = bool(parent and parent != cid)
            if not is_worker and delegators:
                for p_id, (p_ts, p_state, p_del) in delegators.items():
                    if p_id == cid:
                        continue
                    parent_live = now - p_ts < THINKING_STALE_SEC and (p_state in BUSY_STATES or p_state == "watching")
                    if c_first >= p_del - 2.0 and (parent_live or c_first <= p_ts + 5.0):
                        is_worker = True
                        break
            if is_worker:
                variant = (
                    resolve_model_variant(model, self._wardrobe_variants, self._wardrobe_default)
                    if (model and self._wardrobe_variants)
                    else None
                )
                has_err = bool(err_ts is not None and err_ts >= self.started and now - err_ts < 4.0)
                workers.append((c_first, cid, state, mood, variant, has_err))

        workers.sort(key=lambda w: (w[0], w[1]))
        worker_ids = {cid for _, cid, _, _, _, _ in workers}
        messages: list[tuple[float, str, str, str]] = list(native_msgs)
        for f, _ts, _st, _md, _del, _fb, _p, msg_to, msg_ts, _mdl, _ets in records:
            if msg_ts is None or msg_ts < self.started or now - msg_ts >= 6.0 or not msg_to:
                continue
            cid = f.stem
            src = cid if cid in worker_ids else "main"
            dst = msg_to if msg_to in worker_ids else "main"
            if src != dst and (src in worker_ids or dst in worker_ids):
                messages.append((msg_ts, f"{cid}>{msg_to}@{msg_ts:.3f}", src, dst))
        messages.sort(key=lambda m: (m[0], m[1]))
        return {
            "count": len(workers),
            "workers": [
                {"id": cid, "state": st, "mood": md, "variant": var, "err": err}
                for _, cid, st, md, var, err in workers
            ],
            "messages": [{"id": mid, "from": src, "to": dst, "ts": mts} for mts, mid, src, dst in messages],
        }

    def swarm_info(self, force: bool = False) -> dict:
        """Active spawned subagent/swarm workers for scaling Atom and spawning mini-Atoms."""
        now = time.time()
        records = self._scan_conv_records(now, force=force)
        return self._compute_swarm(now, records, force=force)

    def _compute_state(
        self, now: float, emotion_data: dict, force: bool = False
    ) -> tuple[str, str | None]:
        last = self.started
        busy: tuple[float, str, str | None] | None = None
        watching = False
        for f, ts, state, mood in self._scan_convs(now, force=force):
            if ts >= self.started:
                last = max(last, ts)
            stale_sec = TYPING_STALE_SEC if state in SHORT_STALE_STATES else THINKING_STALE_SEC
            if state in BUSY_STATES and ts >= self.started and now - ts < stale_sec:
                if busy is None or ts > busy[0]:
                    busy = (ts, state, mood)
            elif state == "watching" and ts >= self.started and now - ts < THINKING_STALE_SEC:
                watching = True
            elif now - ts > PRUNE_AFTER_SEC:
                f.unlink(missing_ok=True)
                self._convs_cache.pop(f, None)
        if busy:
            return busy[1], busy[2]
        if watching:
            return "watching", None
        try:
            emo_ts = float(emotion_data.get("ts", 0))
        except (TypeError, ValueError):
            emo_ts = 0.0
        if emo_ts >= self.started:
            last = max(last, emo_ts)
        return ("closed" if now - last > SLEEP_AFTER_SEC else "idle"), None

    def _compute_reaction(self, now: float, data: dict) -> tuple[str, float] | None:
        try:
            ts = float(data.get("ts", 0))
        except (TypeError, ValueError):
            return None
        if data.get("emotion") in REACTIONS and ts >= self.started and now - ts < 10:
            return data["emotion"], ts
        return None

    def base(self, force: bool = False) -> str:
        """Most recently active busy conversation wins; otherwise idle/closed."""
        now = time.time()
        emotion_data = self._read_emotion(now, force=force)
        return self._compute_state(now, emotion_data, force=force)[0]

    def mood(self, force: bool = False) -> str | None:
        """Active turn mood ('angry' | 'sad' | None) for the winning busy conversation."""
        now = time.time()
        emotion_data = self._read_emotion(now, force=force)
        return self._compute_state(now, emotion_data, force=force)[1]

    def reaction(self, force: bool = False) -> tuple[str, float] | None:
        now = time.time()
        emotion_data = self._read_emotion(now, force=force)
        return self._compute_reaction(now, emotion_data)

    def limit_info(self, force: bool = False) -> dict:
        """Per-model 5h/weekly quota limit status filtered to unexpired entries."""
        now = time.time()
        data = self._read_limits(now, force=force)
        raw_models = data.get("models")
        limited_models: list[str] = []
        active_model = str(data.get("activeModel") or "")
        active_key = str(data.get("activeKey") or "")
        active_limited = False
        if isinstance(raw_models, dict):
            for key, entry in raw_models.items():
                if not isinstance(entry, dict) or not entry.get("limited"):
                    continue
                try:
                    until = float(entry.get("until", 0))
                except (TypeError, ValueError):
                    until = 0.0
                if until > now:
                    name = str(entry.get("name") or key)
                    limited_models.append(name)
                    if key == active_key or (active_model and name.lower() == active_model.lower()):
                        active_limited = True
        limited_models.sort()
        return {
            "activeModel": active_model,
            "activeLimited": active_limited,
            "limitedModels": limited_models,
        }

    def active_model_from_hook(self, force: bool = False) -> bool:
        return bool(self._read_limits(time.time(), force=force).get("fromHook"))

    def snapshot(self, force: bool = False) -> tuple[str, str | None, tuple[str, float] | None]:
        """Read emotion.json at most once and return (base_state, mood, reaction)."""
        now = time.time()
        emotion_data = self._read_emotion(now, force=force)
        base, mood = self._compute_state(now, emotion_data, force=force)
        return base, mood, self._compute_reaction(now, emotion_data)


# --- page script & skins ----------------------------------------------------

def load_skin_names(assets_dir: Path | None = None) -> list[str]:
    base_dir = assets_dir or (ROOT / "assets")
    if not base_dir.is_dir():
        return []
    names = []
    for sub in base_dir.iterdir():
        if not sub.is_dir():
            continue
        has_state = any(
            meta.stem in STATES and meta.with_suffix(".webp").exists()
            for meta in sub.glob("*.json")
        )
        if has_state:
            names.append(sub.name)
    return sorted(names, key=lambda n: (0 if n == "atom" else 1, n))


_VARIANT_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_VARIANT_ALIAS_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("orchestrator", ("orchestrator", "orchestrate", "coordinator", "planner", "plan", "swarm", "auto", "manager")),
    ("hydrogen", ("hydrogen", "flash", "haiku", "lite", "mini", "nano", "fast", "small")),
    ("neon", ("neon", "sonnet", "gpt", "balanced", "medium")),
    ("carbon", ("carbon", "opus", "ultra", "pro", "heavy", "max", "o1", "o3")),
)


def load_skin_meta(name: str, assets_dir: Path | None = None) -> dict:
    """Read optional skin.json metadata for a skin folder."""
    base_dir = assets_dir or (ROOT / "assets")
    meta_file = base_dir / name / "skin.json"
    if not meta_file.is_file():
        return {}
    try:
        loaded = json.loads(meta_file.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}


def load_skin_variants(name: str, assets_dir: Path | None = None) -> tuple[list[str], str | None]:
    """Return declared outfit variant names and default variant for a skin."""
    base_dir = assets_dir or (ROOT / "assets")
    skin_dir = base_dir / name
    info = load_skin_meta(name, base_dir)
    raw = info.get("variants")
    if not isinstance(raw, list):
        return [], None
    dflt_raw = info.get("defaultVariant")
    dflt = dflt_raw if isinstance(dflt_raw, str) and _VARIANT_RE.fullmatch(dflt_raw) else None
    variants: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not _VARIANT_RE.fullmatch(item) or item in variants:
            continue
        if item == dflt or (skin_dir / "variants" / item).is_dir():
            variants.append(item)
    if not variants:
        return [], None
    if dflt not in variants:
        dflt = variants[0]
    return variants, dflt


def resolve_model_variant(
    model_name: str, variants: list[str], default_variant: str | None = None
) -> str | None:
    """Map an active Antigravity model name onto a skin outfit variant."""
    if not variants:
        return None
    fallback = default_variant if default_variant in variants else variants[0]
    raw = str(model_name or "").strip().lower()
    if not raw:
        return fallback
    tokens = set(re.findall(r"[a-z0-9]+", raw))
    # Pass 1: exact explicit variant match (prioritize orchestrator/carbon/neon/hydrogen then any variant)
    by_lower = {v.lower(): v for v in variants}
    for vlow in ("orchestrator", "carbon", "neon", "hydrogen"):
        if vlow in by_lower and vlow in tokens:
            return by_lower[vlow]
    for vlow, orig in by_lower.items():
        if vlow in tokens:
            return orig
    # Pass 2: alias mapping
    for target, aliases in _VARIANT_ALIAS_GROUPS:
        if target in by_lower and any(a in tokens for a in aliases):
            return by_lower[target]
    return fallback


def load_state_payload(
    name: str, state: str, assets_dir: Path | None = None, variant: str | None = None
) -> dict | None:
    if state not in STATES:
        return None
    base_dir = assets_dir or (ROOT / "assets")
    if variant and _VARIANT_RE.fullmatch(variant):
        vmeta = base_dir / name / "variants" / variant / f"{state}.json"
        vsheet = vmeta.with_suffix(".webp")
        if vmeta.exists() and vsheet.exists():
            return {
                **json.loads(vmeta.read_text(encoding="utf-8")),
                "webp": base64.b64encode(vsheet.read_bytes()).decode(),
            }
    meta = base_dir / name / f"{state}.json"
    sheet = meta.with_suffix(".webp")
    if not (meta.exists() and sheet.exists()):
        return None
    return {
        **json.loads(meta.read_text(encoding="utf-8")),
        "webp": base64.b64encode(sheet.read_bytes()).decode(),
    }


def load_skin_payload(name: str, assets_dir: Path | None = None) -> dict:
    base_dir = assets_dir or (ROOT / "assets")
    skin_dir = base_dir / name
    out: dict[str, dict] = {}
    if not skin_dir.is_dir():
        return out
    for meta in sorted(skin_dir.glob("*.json")):
        sheet = meta.with_suffix(".webp")
        if meta.stem in STATES and sheet.exists():
            out[meta.stem] = {
                **json.loads(meta.read_text(encoding="utf-8")),
                "webp": base64.b64encode(sheet.read_bytes()).decode(),
            }
    return out


_JS_MULTI_OPS = (
    "...", "===", "!==", ">>>", "**=", "&&=", "||=", "??=",
    "==", "!=", "<=", ">=", "&&", "||", "??", "=>",
    "++", "--", "+=", "-=", "*=", "/=", "?.", "<<", ">>",
)
_JS_REGEX_PREV_WORDS = frozenset(
    ("return", "typeof", "in", "of", "case", "throw", "yield", "await", "else", "new", "void", "delete")
)


def _compact_js(path: Path) -> str:
    """Strip comments and non-significant horizontal whitespace from a JS file."""
    js = path.read_text(encoding="utf-8")
    tokens: list[tuple[str, str]] = []
    i, n = 0, len(js)
    while i < n:
        ch = js[i]
        if ch in ('"', "'", "`"):
            q = ch
            j = i + 1
            while j < n:
                if js[j] == "\\":
                    j += 2
                    continue
                if js[j] == q:
                    j += 1
                    break
                j += 1
            tokens.append(("STR", js[i:j]))
            i = j
        elif ch == "/" and i + 1 < n and js[i + 1] == "/":
            j = js.find("\n", i)
            i = n if j < 0 else j
        elif ch == "/" and i + 1 < n and js[i + 1] == "*":
            j = js.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif ch == "/":
            prev = next((t for t in reversed(tokens) if t[0] not in ("WS", "NL")), None)
            if (
                prev is None
                or (prev[0] == "OP" and prev[1] not in (")", "]", "++", "--"))
                or prev[1] in _JS_REGEX_PREV_WORDS
            ):
                j = i + 1
                in_cls = False
                while j < n:
                    if js[j] == "\\":
                        j += 2
                        continue
                    if js[j] == "[":
                        in_cls = True
                    elif js[j] == "]":
                        in_cls = False
                    elif js[j] == "/" and not in_cls:
                        j += 1
                        break
                    j += 1
                while j < n and js[j].isalpha():
                    j += 1
                tokens.append(("REG", js[i:j]))
                i = j
            else:
                tokens.append(("OP", "/"))
                i += 1
        elif ch == "\n":
            tokens.append(("NL", "\n"))
            i += 1
        elif ch in " \t\r":
            while i < n and js[i] in " \t\r":
                i += 1
            tokens.append(("WS", " "))
        elif ch.isalnum() or ch in "_$":
            j = i + 1
            while j < n and (js[j].isalnum() or js[j] in "_$"):
                j += 1
            tokens.append(("ID", js[i:j]))
            i = j
        else:
            for op in _JS_MULTI_OPS:
                if js.startswith(op, i):
                    tokens.append(("OP", op))
                    i += len(op)
                    break
            else:
                tokens.append(("OP", ch))
                i += 1

    out: list[str] = []
    tlen = len(tokens)
    prev_tok: tuple[str, str] | None = None
    for idx, (kind, val) in enumerate(tokens):
        if kind == "WS":
            p = tokens[idx - 1] if idx > 0 else None
            nx = tokens[idx + 1] if idx + 1 < tlen else None
            if p and nx and p[0] == "ID" and nx[0] == "ID":
                out.append(" ")
            elif p and nx and p[0] == "OP" and nx[0] == "OP" and p[1][-1] == nx[1][0] and p[1][-1] in "+-":
                out.append(" ")
        elif kind == "NL":
            if (
                out
                and out[-1] != "\n"
                and not (prev_tok and prev_tok[0] == "OP" and prev_tok[1] in (";", "{", ","))
            ):
                out.append("\n")
        else:
            out.append(val)
            prev_tok = (kind, val)
    return "".join(out).strip()


def load_skin_catalog(assets_dir: Path | None = None) -> list[dict]:
    """Return sorted catalog metadata for each valid skin folder under assets_dir."""
    base_dir = assets_dir or (ROOT / "assets")
    catalog: list[dict] = []
    for name in load_skin_names(base_dir):
        skin_dir = base_dir / name
        states = sum(
            1 for meta in skin_dir.glob("*.json")
            if meta.stem in STATES and meta.with_suffix(".webp").exists()
        )
        info = load_skin_meta(name, base_dir)
        variants, _ = load_skin_variants(name, base_dir)
        default_name = name.replace("-", " ").replace("_", " ").title()
        accent = str(info.get("accent") or "#38bdf8").strip()
        if not re.fullmatch(r"#[0-9a-fA-F]{3,8}", accent):
            accent = "#38bdf8"
        order = info.get("order")
        tagline = info.get("tagline")
        if tagline is None:
            tagline = "Original companion" if name == "atom" else ""
        entry: dict = {
            "id": name,
            "name": str(info.get("name") or default_name),
            "tagline": str(tagline),
            "accent": accent,
            "states": states,
            "_order": order if isinstance(order, (int, float)) else 999,
        }
        if variants:
            entry["variants"] = variants
        catalog.append(entry)
    catalog.sort(key=lambda c: (0 if c["id"] == "atom" else 1, c["_order"], c["id"]))
    for item in catalog:
        item.pop("_order", None)
    return catalog


def _clamp_scale(val) -> float | None:
    """Clamp a persisted or probed scale factor to [0.5, 3.0], or None if invalid."""
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        return None
    return round(min(3.0, max(0.5, float(val))), 2)


def load_prefs(home: Path) -> dict:
    """Read lightweight persisted UI preferences (selected skin and sizes) from prefs.json."""
    return read_json(home / "prefs.json")


def save_prefs(home: Path, data: dict) -> None:
    """Atomically persist UI preferences under ATOM_HOME with owner-only perms."""
    home.mkdir(parents=True, exist_ok=True)
    dst = home / "prefs.json"
    tmp = home / f".prefs.{os.getpid()}.tmp"
    payload = json.dumps(data, sort_keys=True) + "\n"
    try:
        tmp.write_text(payload, encoding="utf-8")
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        os.replace(tmp, dst)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def build_bootstrap_script(
    skin_names: list[str] | None = None,
    default_skin: str | None = None,
    default_scale: float | None = None,
    default_sub_scale: float | None = None,
) -> str:
    """atom_inject.js with skin names and saved prefs inlined; WebP sprites load on demand."""
    names = load_skin_names() if skin_names is None else skin_names
    return (
        _compact_js(ROOT / "atom_inject.js")
        .replace("__ATOM_SKIN_NAMES__", json.dumps(names), 1)
        .replace('"__ATOM_DEFAULT_SKIN__"', json.dumps(default_skin or ""), 1)
        .replace("__ATOM_DEFAULT_SCALE__", json.dumps(_clamp_scale(default_scale)), 1)
        .replace("__ATOM_DEFAULT_SUB_SCALE__", json.dumps(_clamp_scale(default_sub_scale)), 1)
    )


def build_lab_script(assets_dir: Path | None = None) -> str:
    """atom_lab.js with skin catalog metadata inlined for lazy CDP injection."""
    catalog = load_skin_catalog(assets_dir)
    return _compact_js(ROOT / "atom_lab.js").replace(
        "__ATOM_SKIN_CATALOG__", json.dumps(catalog), 1
    )


def build_swarm_script() -> str:
    """atom_swarm.js compacted for lazy CDP injection when subagents/swarms spawn."""
    return _compact_js(ROOT / "atom_swarm.js")


# --- DevTools transports (pipe on POSIX, WebSocket on Windows) ---------------

class Cdp:
    def __init__(self, write_fd: int, read_fd: int) -> None:
        self.w, self.r = write_fd, read_fd
        os.set_blocking(self.w, False)
        os.set_blocking(self.r, False)
        self.buf = b""
        self.wbuf = bytearray()
        self._eof = False
        self.next_id = 0
        self.pending: dict[int, Callable[[dict], None]] = {}

    def read_selectable(self) -> int:
        return self.r

    def write_selectable(self) -> int:
        return self.w

    def has_pending_write(self) -> bool:
        return bool(self.wbuf)

    def flush(self) -> None:
        while self.wbuf:
            try:
                n = self._send(self.wbuf)
            except BlockingIOError:
                break
            if n <= 0:
                break
            del self.wbuf[:n]

    def _send(self, data: bytes | bytearray) -> int:
        return os.write(self.w, data)

    def _recv(self, n: int) -> bytes:
        return os.read(self.r, n)

    def send(self, method: str, params: dict | None = None, session: str | None = None, then=None) -> None:
        self.next_id += 1
        msg: dict = {"id": self.next_id, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        if then:
            self.pending[self.next_id] = then
        self.wbuf += json.dumps(msg).encode() + b"\0"
        self.flush()

    def read(self) -> list[dict] | None:
        """Messages available now; None once the app closed the pipe."""
        if self._eof:
            return None
        eof = False
        while True:
            try:
                chunk = self._recv(1 << 20)
            except BlockingIOError:
                break
            if not chunk:
                eof = True
                break
            self.buf += chunk

        out: list[dict] = []
        if b"\0" in self.buf:
            parts = self.buf.split(b"\0")
            self.buf = parts.pop()
            for raw in parts:
                if not raw:
                    continue
                try:
                    out.append(json.loads(raw))
                except ValueError:
                    pass
        if eof:
            self._eof = True
            if not out:
                return None
        return out

    def close(self) -> None:
        for fd in (self.w, self.r):
            try:
                os.close(fd)
            except OSError:
                pass


class SocketCdp(Cdp):
    """The pipe protocol (NUL-separated JSON) over one end of a socketpair.

    Windows select() only takes sockets, so on Windows two threads copy bytes
    between the app's anonymous pipes and the other end of the pair.
    """

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        sock.setblocking(False)
        self.buf = b""
        self.wbuf = bytearray()
        self._eof = False
        self.next_id = 0
        self.pending: dict[int, Callable[[dict], None]] = {}

    def read_selectable(self) -> socket.socket:  # type: ignore[override]
        return self.sock

    def write_selectable(self) -> socket.socket:  # type: ignore[override]
        return self.sock

    def _send(self, data: bytes | bytearray) -> int:
        return self.sock.send(data)

    def _recv(self, n: int) -> bytes:
        return self.sock.recv(n)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def bridge_pipe(read_fd: int, write_fd: int) -> SocketCdp:
    """Join a pipe pair (read from the app, write to the app) to a selectable SocketCdp."""
    import threading

    ours, theirs = socket.socketpair()
    theirs.setblocking(True)
    lock = threading.Lock()
    running = [2]

    def finished() -> None:
        with lock:
            running[0] -= 1
            last = running[0] == 0
        if last:  # the second thread to stop closes the shared socket
            try:
                theirs.close()
            except OSError:
                pass

    def app_to_sock() -> None:
        try:
            while True:
                chunk = os.read(read_fd, 1 << 16)
                if not chunk:
                    break
                theirs.sendall(chunk)
        except OSError:
            pass
        finally:
            for close in (lambda: theirs.shutdown(socket.SHUT_WR), lambda: os.close(read_fd)):
                try:
                    close()
                except OSError:
                    pass
            finished()

    def sock_to_app() -> None:
        try:
            while True:
                chunk = theirs.recv(1 << 16)
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    view = view[os.write(write_fd, view):]
        except OSError:
            pass
        finally:
            try:
                os.close(write_fd)
            except OSError:
                pass
            finished()

    for fn in (app_to_sock, sock_to_app):
        threading.Thread(target=fn, name=f"atom-{fn.__name__}", daemon=True).start()
    return SocketCdp(ours)


class WinProcess:
    """The parts of subprocess.Popen the launcher uses, for a CreateProcessW handle."""

    def __init__(self, handle: int, pid: int) -> None:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._k32 = k32
        self._handle = handle
        self.pid = pid
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self._wait(0)

    def wait(self, timeout: float | None = None) -> int:
        rc = self._wait(0xFFFFFFFF if timeout is None else int(timeout * 1000))
        if rc is None:
            raise subprocess.TimeoutExpired("Antigravity", timeout or 0)
        return rc

    def _wait(self, ms: int) -> int | None:
        import ctypes
        from ctypes import wintypes

        if self.returncode is not None:
            return self.returncode
        if self._k32.WaitForSingleObject(self._handle, ms) != 0:  # not WAIT_OBJECT_0
            return None
        code = wintypes.DWORD()
        self._k32.GetExitCodeProcess(self._handle, ctypes.byref(code))
        self.returncode = int(code.value)
        return self.returncode

    def terminate(self) -> None:
        if self.poll() is None:
            self._k32.TerminateProcess(self._handle, 1)

    def __del__(self) -> None:
        try:
            self._k32.CloseHandle(self._handle)
        except Exception:
            pass


def crt_fd_block(handles: list[int | None]) -> bytes:
    """MSVC C runtime lpReserved2 layout: int count, count flag bytes, count HANDLEs.

    At startup the child's C runtime turns entry i into file descriptor i.
    That is how Chromium finds its --remote-debugging-pipe fds 3 and 4 on
    Windows (_get_osfhandle(3) / _get_osfhandle(4)).
    """
    import ctypes

    fopen_pipe = 0x01 | 0x08  # FOPEN | FPIPE
    width = ctypes.sizeof(ctypes.c_void_p)
    invalid = (1 << (8 * width)) - 1  # INVALID_HANDLE_VALUE
    flags = bytes(fopen_pipe if h is not None else 0 for h in handles)
    values = [invalid if h is None else h for h in handles]
    return struct.pack("<i", len(handles)) + flags + struct.pack(f"<{len(handles)}{'Q' if width == 8 else 'I'}", *values)


def spawn_with_pipe_fds(argv: list[str]) -> tuple[WinProcess, int, int]:
    """Start argv (Windows) with fd 3 = pipe from us and fd 4 = pipe to us.

    Returns (process, read_fd, write_fd): the launcher's ends of the pipes.
    """
    import ctypes
    from ctypes import wintypes

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                    ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
        wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(STARTUPINFOW),
        ctypes.POINTER(PROCESS_INFORMATION),
    ]
    k32.CreateProcessW.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    to_app_r, to_app_w = os.pipe()      # the app reads fd 3
    from_app_r, from_app_w = os.pipe()  # the app writes fd 4
    pi = PROCESS_INFORMATION()
    try:
        child_in = msvcrt.get_osfhandle(to_app_r)
        child_out = msvcrt.get_osfhandle(from_app_w)
        # Only the app's two ends become inheritable. Everything else the
        # launcher holds stays non-inheritable (PEP 446), so nothing else leaks.
        os.set_handle_inheritable(child_in, True)
        os.set_handle_inheritable(child_out, True)
        block = crt_fd_block([None, None, None, child_in, child_out])
        buf = ctypes.create_string_buffer(block, len(block))
        si = STARTUPINFOW()
        si.cb = ctypes.sizeof(STARTUPINFOW)
        si.cbReserved2 = len(block)
        si.lpReserved2 = ctypes.cast(buf, ctypes.c_void_p).value
        cmdline = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
        if not k32.CreateProcessW(None, cmdline, None, None, True, 0, None, None, ctypes.byref(si), ctypes.byref(pi)):
            err = ctypes.get_last_error()
            if err in (2, 3):  # ERROR_FILE_NOT_FOUND / ERROR_PATH_NOT_FOUND
                raise FileNotFoundError(err, ctypes.FormatError(err), argv[0])
            raise OSError(err, ctypes.FormatError(err))
    except BaseException:
        for fd in (to_app_w, from_app_r):
            os.close(fd)
        raise
    finally:
        # The app holds its own copies now; keeping ours would hold the pipes open forever.
        os.close(to_app_r)
        os.close(from_app_w)
    k32.CloseHandle(pi.hThread)
    return WinProcess(int(pi.hProcess), int(pi.dwProcessId)), from_app_r, to_app_w


def _xor_mask(mask: bytes, payload: bytes) -> bytes:
    n = len(payload)
    if not n:
        return b""
    rep = (mask * ((n // 4) + 1))[:n]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(rep, "big")).to_bytes(n, "big")


def _encode_ws_frame(opcode: int, payload: bytes, masked: bool = True) -> bytes:
    n = len(payload)
    mask_bit = 0x80 if masked else 0x00
    head = bytearray([0x80 | (opcode & 0x0F)])
    if n < 126:
        head.append(mask_bit | n)
    elif n < 65536:
        head.extend((mask_bit | 126, *struct.pack("!H", n)))
    else:
        head.extend((mask_bit | 127, *struct.pack("!Q", n)))
    if masked:
        mask = os.urandom(4)
        head.extend(mask)
        return bytes(head) + _xor_mask(mask, payload)
    return bytes(head) + payload


class WsCdp:
    """Stdlib non-blocking RFC 6455 WebSocket CDP transport (used on Windows)."""

    def __init__(self, sock: socket.socket, initial_buf: bytes = b"") -> None:
        self.sock = sock
        self.sock.setblocking(False)
        self.buf = bytearray(initial_buf)
        self._frag = bytearray()
        self.wbuf = bytearray()
        self._eof = False
        self._close_sent = False
        self.next_id = 0
        self.pending: dict[int, Callable[[dict], None]] = {}

    def read_selectable(self) -> socket.socket:
        return self.sock

    def write_selectable(self) -> socket.socket:
        return self.sock

    def has_pending_write(self) -> bool:
        return bool(self.wbuf)

    def flush(self) -> None:
        while self.wbuf:
            try:
                n = self.sock.send(self.wbuf)
            except BlockingIOError:
                break
            if n <= 0:
                break
            del self.wbuf[:n]

    def send(self, method: str, params: dict | None = None, session: str | None = None, then=None) -> None:
        self.next_id += 1
        msg: dict = {"id": self.next_id, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        if then:
            self.pending[self.next_id] = then
        self.wbuf += _encode_ws_frame(0x1, json.dumps(msg).encode("utf-8"), masked=True)
        self.flush()

    def read(self) -> list[dict] | None:
        if self._eof:
            return None
        eof = False
        while True:
            try:
                chunk = self.sock.recv(1 << 20)
            except BlockingIOError:
                break
            if not chunk:
                eof = True
                break
            self.buf.extend(chunk)

        out: list[dict] = []
        while len(self.buf) >= 2:
            b0, b1 = self.buf[0], self.buf[1]
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            pos = 2
            if length == 126:
                if len(self.buf) < pos + 2:
                    break
                length = struct.unpack("!H", self.buf[pos : pos + 2])[0]
                pos += 2
            elif length == 127:
                if len(self.buf) < pos + 8:
                    break
                length = struct.unpack("!Q", self.buf[pos : pos + 8])[0]
                pos += 8
            mask = b""
            if masked:
                if len(self.buf) < pos + 4:
                    break
                mask = bytes(self.buf[pos : pos + 4])
                pos += 4
            if len(self.buf) < pos + length:
                break
            payload = bytes(self.buf[pos : pos + length])
            del self.buf[: pos + length]
            if masked and payload:
                payload = _xor_mask(mask, payload)

            if opcode == 0x8:  # close
                if not self._close_sent:
                    self._close_sent = True
                    self.wbuf += _encode_ws_frame(0x8, payload[:2], masked=True)
                    try:
                        self.flush()
                    except OSError:
                        pass
                self._eof = True
                break
            if opcode == 0x9:  # ping
                self.wbuf += _encode_ws_frame(0xA, payload, masked=True)
                self.flush()
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode in (0x0, 0x1, 0x2):
                self._frag.extend(payload)
                if fin:
                    raw = bytes(self._frag)
                    self._frag.clear()
                    try:
                        out.append(json.loads(raw))
                    except ValueError:
                        pass

        if eof or self._eof:
            self._eof = True
            if not out:
                return None
        return out

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def ws_connect(ws_url: str) -> WsCdp:
    parsed = urllib.parse.urlparse(ws_url)
    host = parsed.hostname or "127.0.0.1"
    if host not in ("127.0.0.1", "localhost", "::1"):
        # Never follow a DevTools endpoint off this machine (local-only invariant).
        raise OSError(f"refusing non-loopback DevTools endpoint: {host}")
    port = parsed.port or 80
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    sock = socket.create_connection((host, port), timeout=5.0)
    sock.settimeout(None)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    req = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        f"Upgrade: websocket\r\n"
        f"Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        f"Sec-WebSocket-Version: 13\r\n\r\n"
    ).encode("ascii")
    sock.sendall(req)
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            sock.close()
            raise OSError("WebSocket handshake closed")
        buf += chunk
    hdr_bytes, rest = buf.split(b"\r\n\r\n", 1)
    hdr_lines = hdr_bytes.decode("latin1").splitlines()
    if not hdr_lines or "101" not in hdr_lines[0]:
        sock.close()
        raise OSError(f"WebSocket handshake failed: {hdr_lines[0] if hdr_lines else ''}")
    expected = base64.b64encode(
        hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
    ).decode("ascii")
    accept_ok = any(
        line.lower().startswith("sec-websocket-accept:")
        and line.split(":", 1)[1].strip() == expected
        for line in hdr_lines[1:]
    )
    if not accept_ok:
        sock.close()
        raise OSError("Invalid Sec-WebSocket-Accept")
    return WsCdp(sock, rest)


class Atom:
    def __init__(self, cdp: Cdp | WsCdp, state: StateReader | None = None, assets_dir: Path | None = None) -> None:
        self.cdp = cdp
        self.assets_dir = assets_dir
        self.skin_names = load_skin_names(assets_dir)
        self.skin_variants: dict[str, tuple[list[str], str | None]] = {
            n: load_skin_variants(n, assets_dir) for n in self.skin_names
        }
        self.any_variants = any(self.has_variants(n) for n in self.skin_names)
        self.skin_cache: dict[str, dict] = {}
        self.state_cache: dict[tuple[str, str | None, str], dict | None] = {}
        self.state = state or StateReader()
        prefs = load_prefs(self.state.home)
        raw_saved = prefs.get("skin")
        self.saved_skin: str | None = raw_saved if isinstance(raw_saved, str) and raw_saved in self.skin_names else None
        self.saved_scale: float | None = _clamp_scale(prefs.get("scale"))
        self.saved_sub_scale: float | None = _clamp_scale(prefs.get("subScale"))
        self.first_skin = FIRST_RUN_SKIN if FIRST_RUN_SKIN in self.skin_names else (self.skin_names[0] if self.skin_names else "atom")
        self.script = self._build_script()
        self.lab_script = build_lab_script(assets_dir)
        self.swarm_script = build_swarm_script()
        self.sessions: dict[str, str] = {}   # targetId -> sessionId
        self.session_skin: dict[str, str] = {}
        self.session_sizes: dict[str, tuple[float, float]] = {}
        self.session_variant: dict[str, str | None] = {}
        self.session_ui_model: dict[str, str] = {}
        self.loaded_states: dict[str, set[str]] = {}
        self.loaded_outfits: dict[str, set[tuple[str, str]]] = {}
        self.preview_loaded: dict[str, set[tuple[str, str]]] = {}
        self.ready_sessions: set[str] = set()
        self.lab_sessions: set[str] = set()
        self.swarm_sessions: set[str] = set()
        self.newdoc_script_ids: dict[str, str] = {}    # sessionId -> addScriptToEvaluateOnNewDocument id
        self.probing_sessions: set[str] = set()
        self.loading_sessions: dict[str, str] = {}
        self.last_resync: dict[str, float] = {}
        self.last_inject: dict[str, float] = {}
        self.attaching: set[str] = set()
        self.sent_base: str | None = None
        self.sent_mood: str | None = None
        self.sent_reaction: float | None = None
        self.sent_limit: tuple[bool, str, tuple[str, ...]] = (False, "", ())
        self.sent_swarm: tuple[
            int, tuple[tuple[str, str, str | None, str | None, bool], ...], tuple[str, ...]
        ] = (0, (), ())
        self.last_hook_model: str = ""
        self.last_hook_model_sig: tuple[str, bool] = ("", False)
        self.last_preload = 0.0

    def has_variants(self, name: str) -> bool:
        variants, _ = self.skin_variants.get(name, ([], None))
        return bool(variants)

    def _resolve_variant(self, name: str, model_name: str = "") -> str | None:
        variants, dflt = self.skin_variants.get(name, ([], None))
        return resolve_model_variant(model_name, variants, dflt) if variants else None

    def get_skin_payload(self, name: str) -> dict:
        if name not in self.skin_cache:
            self.skin_cache[name] = load_skin_payload(name, self.assets_dir)
        return self.skin_cache[name]

    def get_state_payload(self, name: str, state: str, variant: str | None = None) -> dict | None:
        key = (name, variant, state)
        if key not in self.state_cache:
            self.state_cache[key] = load_state_payload(name, state, self.assets_dir, variant=variant)
        return self.state_cache[key]

    def start(self) -> None:
        self.cdp.send("Target.setDiscoverTargets", {"discover": True})

    @staticmethod
    def _swarm_key(swarm: dict) -> tuple[int, tuple[tuple[str, str, str | None, str | None, bool], ...], tuple[str, ...]]:
        return (
            swarm["count"],
            tuple((w["id"], w["state"], w["mood"], w.get("variant"), bool(w.get("err"))) for w in swarm["workers"]),
            tuple(m["id"] for m in swarm.get("messages", ())),
        )

    def _build_script(self) -> str:
        return build_bootstrap_script(
            self.skin_names,
            default_skin=self.saved_skin,
            default_scale=self.saved_scale,
            default_sub_scale=self.saved_sub_scale,
        )

    def _persist_prefs(self) -> None:
        data: dict[str, object] = {}
        if self.saved_skin is not None:
            data["skin"] = self.saved_skin
        if self.saved_scale is not None:
            data["scale"] = self.saved_scale
        if self.saved_sub_scale is not None:
            data["subScale"] = self.saved_sub_scale
        save_prefs(self.state.home, data)
        self.script = self._build_script()
        self._refresh_new_document_scripts()

    def _reset_session_view(self, sid: str, full: bool = False) -> None:
        self.ready_sessions.discard(sid)
        self.lab_sessions.discard(sid)
        self.swarm_sessions.discard(sid)
        self.loaded_states.pop(sid, None)
        self.loaded_outfits.pop(sid, None)
        self.preview_loaded.pop(sid, None)
        self.session_ui_model.pop(sid, None)
        self.session_variant.pop(sid, None)
        self.session_sizes.pop(sid, None)
        if full:
            self.loading_sessions.pop(sid, None)
            self.session_skin.pop(sid, None)
            self.last_resync.pop(sid, None)

    def _drop_session(self, sid: str) -> None:
        self._reset_session_view(sid, full=True)
        self.probing_sessions.discard(sid)
        self.last_inject.pop(sid, None)
        self.newdoc_script_ids.pop(sid, None)

    def _add_new_document_script(self, session: str) -> None:
        """(Re)register the script a reload runs, replacing the one added before."""
        old = self.newdoc_script_ids.pop(session, None)
        if old:
            self.cdp.send("Page.removeScriptToEvaluateOnNewDocument", {"identifier": old}, session)

        def stored(result: dict) -> None:
            ident = (result or {}).get("identifier")
            if isinstance(ident, str) and session in self.sessions.values():
                self.newdoc_script_ids[session] = ident

        self.cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": self.script}, session, then=stored)

    def _refresh_new_document_scripts(self) -> None:
        """Re-register the reload script so a reload boots the skin the user just picked."""
        for session in list(self.sessions.values()):
            self._add_new_document_script(session)

    def ensure_preview_state(self, session: str, skin: str, state: str = "idle") -> bool:
        loaded = self.preview_loaded.setdefault(session, set())
        if (skin, state) in loaded:
            return False
        data = self.get_state_payload(skin, state)
        if not data:
            return False
        loaded.add((skin, state))
        self.cdp.send(
            "Runtime.evaluate",
            {"expression": f"window.__atom&&__atom.__loadState({json.dumps(skin)},{json.dumps(state)},{json.dumps(data)},true)"},
            session,
        )
        return True

    def ensure_state(
        self, session: str, skin: str, state: str, then=None, variant: str | None = None
    ) -> bool:
        loaded = self.loaded_states.setdefault(session, set())
        if state in loaded:
            if then:
                then({})
            return False
        use_variant = variant if variant is not None else self.session_variant.get(session)
        data = self.get_state_payload(skin, state, variant=use_variant)
        if not data:
            if then:
                then({})
            return False
        loaded.add(state)
        self.cdp.send(
            "Runtime.evaluate",
            {"expression": f"window.__atom&&__atom.__loadState({json.dumps(skin)},{json.dumps(state)},{json.dumps(data)})"},
            session,
            then=then,
        )
        return True

    def _switch_session_variant(self, session: str, skin: str, new_variant: str | None) -> None:
        if new_variant == self.session_variant.get(session):
            return
        self.session_variant[session] = new_variant
        self.loaded_states[session] = set()
        pre = self.preview_loaded.get(session)
        if pre:
            pre.difference_update({(s, st) for (s, st) in pre if s == skin})
        if self.sent_swarm[0] == 0:
            self.cdp.send(
                "Runtime.evaluate",
                {"expression": f"window.__atom&&__atom.__resetSkin({json.dumps(skin)})"},
                session,
            )
        base, _, _ = self.state.snapshot()
        lim = self.state.limit_info()
        initial: list[str] = []
        for st in (base, *CORE_STATES):
            if st not in initial:
                initial.append(st)
        if lim["activeLimited"] and "closed" not in initial:
            initial.append("closed")
        for st in initial:
            self.ensure_state(session, skin, st, variant=new_variant)
        swarm = self.state.swarm_info()
        if swarm["count"] > 0:
            self._sync_swarm(swarm, sessions=[session])

    def handle(self, msg: dict) -> None:
        if "id" in msg:
            if "error" in msg:
                log(f"cdp error: {msg['error']}")
            cb = self.cdp.pending.pop(msg["id"], None)
            if cb:
                cb(msg.get("result") or {})
            return
        method, params = msg.get("method"), msg.get("params") or {}
        if method in ("Target.targetCreated", "Target.targetInfoChanged"):
            info = params.get("targetInfo") or {}
            tid = info.get("targetId")
            if tid in self.sessions and not HUB_URL.match(info.get("url", "")):
                # An attached page navigated off the local hub: stop injecting there.
                sid = self.sessions.pop(tid)
                self.cdp.send("Target.detachFromTarget", {"sessionId": sid})
                self._drop_session(sid)
                return
            self.maybe_attach(info)
        elif method in ("Target.targetDestroyed", "Target.detachedFromTarget"):
            tid = params.get("targetId")
            sid = params.get("sessionId")
            if tid is None and sid is not None:  # detachedFromTarget names the session
                tid = next((t for t, s in self.sessions.items() if s == sid), None)
            if tid is not None:
                sid = self.sessions.pop(tid, sid)
                self.attaching.discard(tid)
            if sid is not None:
                self._drop_session(sid)

    def probe_session(self, session: str) -> None:
        if session in self.probing_sessions or session not in self.sessions.values():
            return
        self.probing_sessions.add(session)
        watch_model = self.any_variants

        def on_probe(result: dict) -> None:
            self.probing_sessions.discard(session)
            if session not in self.sessions.values():
                return
            raw_val = ((result or {}).get("result") or {}).get("value")
            ui_model = ""
            fresh = False
            raw_sizes = None
            if isinstance(raw_val, dict) and "n" in raw_val:
                val = raw_val.get("n")
                ui_model = str(raw_val.get("m") or "").strip()
                raw_sizes = raw_val.get("sz")
                fresh = bool(raw_val.get("f"))
            else:
                val = raw_val
            now_mono = time.monotonic()
            if raw_val is False:
                self._reset_session_view(session, full=True)
                if now_mono - self.last_inject.get(session, 0.0) >= 1.5:
                    self.last_inject[session] = now_mono
                    self._add_new_document_script(session)
                    self.cdp.send("Runtime.evaluate", {"expression": self.script}, session)
                return

            if fresh:
                self._reset_session_view(session)

            if isinstance(raw_sizes, (list, tuple)) and len(raw_sizes) == 2:
                sc = _clamp_scale(raw_sizes[0])
                ssc = _clamp_scale(raw_sizes[1])
                if sc is not None and ssc is not None:
                    prev = self.session_sizes.get(session)
                    self.session_sizes[session] = (sc, ssc)
                    if prev is None:
                        changed = False
                        if self.saved_scale is None and sc != 1.0:
                            self.saved_scale = sc
                            changed = True
                        if self.saved_sub_scale is None and ssc != 1.0:
                            self.saved_sub_scale = ssc
                            changed = True
                        if changed:
                            self._persist_prefs()
                    elif prev != (sc, ssc):
                        if sc != self.saved_scale or ssc != self.saved_sub_scale:
                            self.saved_scale = sc
                            self.saved_sub_scale = ssc
                            self._persist_prefs()

            ui_changed = False
            if watch_model and ui_model and ui_model != self.session_ui_model.get(session, ""):
                self.session_ui_model[session] = ui_model
                ui_changed = True

            if isinstance(val, str) and val in self.skin_names:
                if self.loading_sessions.get(session) == val:
                    return
                if (session in self.ready_sessions or (self.saved_skin is None and val != self.first_skin)) and val != self.saved_skin:
                    self.saved_skin = val
                    self._persist_prefs()
                self.loading_sessions[session] = val
                self.session_skin[session] = val
                self.loaded_states[session] = set()
                preloaded = self.preview_loaded.get(session, set())

                def on_loaded(_res: dict) -> None:
                    if self.loading_sessions.get(session) == val:
                        self.loading_sessions.pop(session, None)

                base, mood, _ = self.state.snapshot()
                lim = self.state.limit_info()
                _, dflt_var = self.skin_variants.get(val, ([], None))
                variant = self._resolve_variant(val, self.session_ui_model.get(session) or lim.get("activeModel", ""))
                self.session_variant[session] = variant
                reuse_preview = (not self.has_variants(val)) or (variant == dflt_var)

                initial = list(CORE_STATES)
                if base not in initial:
                    initial.append(base)
                if lim["activeLimited"] and "closed" not in initial:
                    initial.append("closed")
                sent_cb = False
                for st in initial:
                    if reuse_preview and (val, st) in preloaded:
                        self.loaded_states[session].add(st)
                        continue
                    self.ensure_state(session, val, st, then=(None if sent_cb else on_loaded), variant=variant)
                    sent_cb = True
                if not sent_cb:
                    self.loading_sessions.pop(session, None)
                lim_expr = (
                    f",__atom.setLimit({json.dumps(lim)})"
                    if (lim["activeLimited"] or lim["limitedModels"] or lim["activeModel"])
                    else ""
                )
                self.cdp.send(
                    "Runtime.evaluate",
                    {"expression": f"window.__atom&&(__atom.setBase({json.dumps(base)}),__atom.setMood({json.dumps(mood)}),__atom.__markSynced({json.dumps(val)}){lim_expr})"},
                    session,
                )
                self.sent_limit = (bool(lim["activeLimited"]), lim["activeModel"], tuple(lim["limitedModels"]))
                if lim.get("activeModel"):
                    self.last_hook_model = str(lim["activeModel"]).strip()
                    self.last_hook_model_sig = (self.last_hook_model, self.state.active_model_from_hook())
                self.ready_sessions.add(session)
                self.last_resync[session] = 0.0 if (self.has_variants(val) and session not in self.session_ui_model) else now_mono
                swarm = self.state.swarm_info()
                if swarm["count"] > 0:
                    self._sync_swarm(swarm, sessions=[session])
                    if len(self.ready_sessions) == 1:
                        self.sent_swarm = self._swarm_key(swarm)
                return

            if ui_changed:
                active_skin = self.session_skin.get(session, "")
                if self.has_variants(active_skin):
                    lim = self.state.limit_info()
                    target_var = self._resolve_variant(active_skin, ui_model or lim.get("activeModel", ""))
                    if target_var != self.session_variant.get(session):
                        self._switch_session_variant(session, active_skin, target_var)

            if isinstance(val, dict):
                if val.get("lab") and session not in self.lab_sessions:
                    self.cdp.send("Runtime.evaluate", {"expression": self.lab_script}, session)
                    self.lab_sessions.add(session)
                previews = val.get("previews")
                if isinstance(previews, list):
                    for sname in previews[:6]:
                        if isinstance(sname, str) and sname in self.skin_names:
                            self.ensure_preview_state(session, sname, "idle")
                self.last_resync[session] = now_mono
            elif session in self.ready_sessions:
                self.last_resync[session] = now_mono

        expr = (
            "window.__atom?{n:__atom.needSkin(),m:(__atom.checkLimit&&__atom.checkLimit(),__atom.state.uiModel||''),sz:[__atom.state.scale,__atom.state.subScale],f:!__atom.__p&&(__atom.__p=1)}:false"
            if watch_model
            else "window.__atom?{n:__atom.needSkin(),sz:[__atom.state.scale,__atom.state.subScale],f:!__atom.__p&&(__atom.__p=1)}:false"
        )
        self.cdp.send(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True},
            session,
            then=on_probe,
        )

    def probe_sessions(self) -> None:
        now_mono = time.monotonic()
        for session in list(self.sessions.values()):
            if session not in self.ready_sessions:
                self.probe_session(session)
            elif now_mono - self.last_resync.get(session, 0.0) >= RESYNC_SEC:
                self.probe_session(session)

    def maybe_attach(self, info: dict) -> None:
        tid = info.get("targetId")
        if (
            info.get("type") != "page"
            or not HUB_URL.match(info.get("url", ""))
            or tid in self.sessions
            or tid in self.attaching
        ):
            return
        self.attaching.add(tid)

        def attached(result: dict) -> None:
            self.attaching.discard(tid)
            session = result.get("sessionId")
            if not session:
                return
            self.sessions[tid] = session
            self.last_inject[session] = time.monotonic()
            self._add_new_document_script(session)
            self.cdp.send("Runtime.evaluate", {"expression": self.script}, session)
            self.probe_session(session)
            log(f"on the prompt bar of {info.get('url', '').split('#')[0]}")

        self.cdp.send("Target.attachToTarget", {"targetId": tid, "flatten": True}, then=attached)

    def _ensure_wardrobe_outfit(self, session: str, variant: str, state: str) -> bool:
        if "v2-wardrobe" not in self.skin_names:
            return False
        loaded = self.loaded_outfits.setdefault(session, set())
        if (variant, state) in loaded:
            return False
        data = self.get_state_payload("v2-wardrobe", state, variant=variant)
        if not data:
            return False
        loaded.add((variant, state))
        virtual_skin = f"v2-wardrobe@{variant}"
        self.cdp.send(
            "Runtime.evaluate",
            {"expression": f"window.__atom&&__atom.__loadState({json.dumps(virtual_skin)},{json.dumps(state)},{json.dumps(data)},true)"},
            session,
        )
        return True

    def _sync_swarm(self, swarm: dict, sessions: list[str] | None = None) -> None:
        targets = list(self.ready_sessions) if sessions is None else sessions
        if not targets:
            return
        workers = swarm.get("workers", ())
        worker_states = {w["state"] for w in workers if w.get("state")}
        variant_states: dict[str, set[str]] = {}
        for w in workers:
            var = w.get("variant")
            if var:
                sts = variant_states.setdefault(var, {"idle", "working", "thinking"})
                if w.get("state"):
                    sts.add(w["state"])
        active = swarm.get("count", 0) > 0 or bool(swarm.get("messages"))
        for session in targets:
            if active and session not in self.swarm_sessions:
                self.cdp.send("Runtime.evaluate", {"expression": self.swarm_script}, session)
                self.swarm_sessions.add(session)
            if active:
                for ost in (
                    "idle", "delegating", "thinking", "working",
                    "running", "exploring", "typing", "watching",
                    "asking", "dance",
                ):
                    self._ensure_wardrobe_outfit(session, "orchestrator", ost)
                for var, sts in variant_states.items():
                    for st in sorted(sts):
                        self._ensure_wardrobe_outfit(session, var, st)
            skin = self.session_skin.get(session)
            if skin and worker_states:
                for st in sorted(worker_states):
                    self.ensure_state(session, skin, st)
            self.cdp.send(
                "Runtime.evaluate",
                {"expression": f"window.__atom&&__atom.setSwarm({json.dumps(swarm)})"},
                session,
            )

    def eval_all(self, expr: str, ensure: str | None = None) -> None:
        for session in list(self.ready_sessions):
            if ensure:
                skin = self.session_skin.get(session)
                if skin:
                    self.ensure_state(session, skin, ensure)
                if self.sent_swarm[0] > 0 or session in self.swarm_sessions:
                    self._ensure_wardrobe_outfit(session, "orchestrator", ensure)
            self.cdp.send("Runtime.evaluate", {"expression": expr}, session)

    def trickle_preload(self) -> None:
        now_mono = time.monotonic()
        if now_mono - self.last_preload < PRELOAD_INTERVAL_SEC:
            return
        pending_fn = getattr(self.cdp, "has_pending_write", None)
        if pending_fn and pending_fn():
            return
        for session in list(self.ready_sessions):
            skin = self.session_skin.get(session)
            if not skin:
                continue
            variant = self.session_variant.get(session)
            loaded = self.loaded_states.get(session, set())
            if "thinking" not in loaded and self.get_state_payload(skin, "thinking", variant=variant) is not None:
                self.ensure_state(session, skin, "thinking", variant=variant)
                self.last_preload = now_mono
                return
            if session not in self.lab_sessions:
                self.cdp.send("Runtime.evaluate", {"expression": self.lab_script}, session)
                self.lab_sessions.add(session)
                self.last_preload = now_mono
                return
            for st in PRELOAD_ORDER:
                if st not in loaded and self.get_state_payload(skin, st, variant=variant) is not None:
                    self.ensure_state(session, skin, st, variant=variant)
                    self.last_preload = now_mono
                    return
            if session not in self.swarm_sessions:
                self.cdp.send("Runtime.evaluate", {"expression": self.swarm_script}, session)
                self.swarm_sessions.add(session)
                self.last_preload = now_mono
                return

    def poll(self, force: bool = False) -> None:
        if self.sessions:
            self.probe_sessions()
        if not self.ready_sessions:
            return
        base, mood, reaction = self.state.snapshot(force=force)
        changed = False
        if base != self.sent_base:
            self.eval_all(f"window.__atom&&__atom.setBase({json.dumps(base)})", ensure=base)
            self.sent_base = base
            changed = True
        if mood != self.sent_mood:
            self.eval_all(f"window.__atom&&__atom.setMood({json.dumps(mood)})")
            self.sent_mood = mood
            changed = True
        lim = self.state.limit_info(force=force)
        hook_model = str(lim.get("activeModel") or "").strip()
        from_hook = self.state.active_model_from_hook(force=force)
        if hook_model and (hook_model, from_hook) != self.last_hook_model_sig:
            self.last_hook_model_sig = (hook_model, from_hook)
            self.last_hook_model = hook_model
            for session in list(self.ready_sessions):
                skin = self.session_skin.get(session, "")
                if self.has_variants(skin):
                    if self.session_ui_model.get(session) and from_hook:
                        continue
                    target_var = self._resolve_variant(skin, hook_model)
                    if target_var != self.session_variant.get(session):
                        self._switch_session_variant(session, skin, target_var)
                        changed = True
        lim_key = (bool(lim["activeLimited"]), lim["activeModel"], tuple(lim["limitedModels"]))
        if lim_key != self.sent_limit:
            self.eval_all(
                f"window.__atom&&__atom.setLimit({json.dumps(lim)})",
                ensure="closed" if lim["activeLimited"] else None,
            )
            self.sent_limit = lim_key
            changed = True
        if reaction and reaction[1] != self.sent_reaction:
            self.eval_all(
                f"window.__atom&&__atom.react({json.dumps(reaction[0])},{json.dumps(reaction[1])})",
                ensure=reaction[0],
            )
            self.sent_reaction = reaction[1]
            changed = True
        swarm = self.state.swarm_info(force=force)
        swarm_key = self._swarm_key(swarm)
        if swarm_key != self.sent_swarm:
            self._sync_swarm(swarm)
            self.sent_swarm = swarm_key
            changed = True
        if not changed:
            self.trickle_preload()


# --- main -------------------------------------------------------------------

def _acquire_lock(lock_file) -> bool:
    fd = lock_file.fileno()
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
    if msvcrt is not None:
        try:
            os.lseek(fd, 0, os.SEEK_END)
            if os.lseek(fd, 0, os.SEEK_CUR) == 0:
                os.write(fd, b"0")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    return True


def _release_lock(lock_file) -> None:
    fd = lock_file.fileno()
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
    elif msvcrt is not None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


def _open_notify_socket(home: Path) -> tuple[socket.socket | None, Path | None, Path | None]:
    if hasattr(socket, "AF_UNIX") and os.name != "nt":
        sock_path = home / "notify.sock"
        sock_path.unlink(missing_ok=True)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        sock.setblocking(False)
        try:
            sock.bind(str(sock_path))
            os.chmod(sock_path, 0o600)
            return sock, sock_path, None
        except OSError as e:
            log(f"notify socket disabled: {e!r}")
            sock.close()
            return None, None, None
    port_path = home / "notify.port"
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        port_path.write_text(str(port), encoding="utf-8")
        return sock, None, port_path
    except OSError as e:
        log(f"notify port disabled: {e!r}")
        sock.close()
        return None, None, None


def _pick_free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _discover_ws_url(port: int, app: subprocess.Popen, timeout: float = 15.0) -> str | None:
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/json/version"
    while time.monotonic() < deadline:
        if app.poll() is not None:
            return None
        try:
            with _NO_PROXY_OPENER.open(url, timeout=1.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                ws_url = data.get("webSocketDebuggerUrl")
                if ws_url:
                    return ws_url
        except Exception:
            pass
        time.sleep(0.1)
    return None


def _launch_posix(binary: str, args: list[str]) -> tuple[subprocess.Popen, Cdp]:
    to_app_r, to_app_w = os.pipe()
    from_app_r, from_app_w = os.pipe()

    def wire_fds() -> None:
        a = fcntl.fcntl(to_app_r, fcntl.F_DUPFD_CLOEXEC, 10)
        b = fcntl.fcntl(from_app_w, fcntl.F_DUPFD_CLOEXEC, 10)
        os.dup2(a, 3)
        os.dup2(b, 4)
        os.close(a)
        os.close(b)

    try:
        app = subprocess.Popen(
            [binary, "--remote-debugging-pipe", *args],
            pass_fds=(3, 4),
            preexec_fn=wire_fds,
        )
    except Exception:
        for fd in (to_app_r, to_app_w, from_app_r, from_app_w):
            try:
                os.close(fd)
            except OSError:
                pass
        raise
    os.close(to_app_r)
    os.close(from_app_w)
    return app, Cdp(to_app_w, from_app_r)


def _launch_windows(binary: str, args: list[str]) -> tuple[subprocess.Popen | WinProcess, SocketCdp | WsCdp | None]:
    if os.environ.get("ATOM_WIN_DEVTOOLS", "").strip().lower() != "port":
        app, read_fd, write_fd = spawn_with_pipe_fds([binary, "--remote-debugging-pipe", *args])
        return app, bridge_pipe(read_fd, write_fd)
    # Opt-in fallback: an unauthenticated loopback port any local process can use.
    log("ATOM_WIN_DEVTOOLS=port: DevTools is on a loopback TCP port other local programs can reach.", color="33")
    port = _pick_free_port()
    app = subprocess.Popen([binary, f"--remote-debugging-port={port}", *args])
    ws_url = _discover_ws_url(port, app)
    if not ws_url:
        return app, None
    return app, ws_connect(ws_url)


def sync_hook_copy(src: Path, target: Path) -> bool:
    """Copy the hooks plugin into target (Windows), refreshing stale files.

    An outdated copy can block every tool call, so files are rewritten when
    this checkout changes, keeping the Python command an earlier install
    chose. Returns True if anything was written.
    """
    old_hooks = target / "hooks.json"
    m = None
    if old_hooks.is_file():
        m = re.search(r'"command":\s*"(.+?) -S -I \./atom_hook\.py', old_hooks.read_text(encoding="utf-8"))
    hook_py = m.group(1) if m else ("py -3" if shutil.which("py") else "python")
    hooks_raw = (src / "hooks.json").read_text(encoding="utf-8")
    files = {
        "plugin.json": (src / "plugin.json").read_bytes(),
        "atom_hook.py": (src / "atom_hook.py").read_bytes(),
        # The Antigravity CLI status line runs from the plugin dir too (CLI.md).
        "atom_status.py": (src / "atom_status.py").read_bytes(),
        "atom_cli_setup.py": (src / "atom_cli_setup.py").read_bytes(),
        "hooks.json": hooks_raw.replace(
            "python3 -S -I ./atom_hook.py", f"{hook_py} -S -I ./atom_hook.py"
        ).encode("utf-8"),
    }
    stale = [n for n, data in files.items() if not (target / n).is_file() or (target / n).read_bytes() != data]
    if stale:
        target.mkdir(parents=True, exist_ok=True)
        for name in stale:
            (target / name).write_bytes(files[name])
    return bool(stale)


def ensure_hooks_installed(plugins_dir: Path | None = None, root: Path | None = None) -> Path | None:
    """Link (POSIX) or copy and refresh (Windows) the hooks plugin into Antigravity's plugins dir."""
    src = root or ROOT
    if not ((src / "plugin.json").is_file() and (src / "hooks.json").is_file()):
        return None
    base_dir = plugins_dir or Path(
        os.environ.get("ANTIGRAVITY_PLUGINS_DIR") or Path.home() / ".gemini" / "config" / "plugins"
    )
    target = base_dir / "atom"
    try:
        if os.name != "nt":
            if target.exists() or target.is_symlink():
                return target
            base_dir.mkdir(parents=True, exist_ok=True)
            target.symlink_to(src)
        else:
            if not sync_hook_copy(src, target):
                return target
        log(f"installed hooks plugin -> {target}")
        return target
    except OSError as e:
        log(f"hooks auto-setup skipped: {e!r}")
        return None


def main() -> int:
    # Launched from a desktop entry, stdio may be closed; make sure pipes
    # don't land on fds 0-2.
    if os.name != "nt":
        for fd in (0, 1, 2):
            try:
                os.fstat(fd)
            except OSError:
                os.open(os.devnull, os.O_RDWR)

    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(HOME, 0o700)
        except OSError:
            pass
    ensure_hooks_installed()
    prune_temp_files(HOME)
    lock_file = open(HOME / "launcher.lock", "a+", encoding="utf-8")
    is_primary = _acquire_lock(lock_file)

    notify_sock: socket.socket | None = None
    sock_path: Path | None = None
    port_path: Path | None = None
    if is_primary:
        notify_sock, sock_path, port_path = _open_notify_socket(HOME)

    binary = app_binary()
    transport = "port" if sys.platform == "win32" and os.environ.get("ATOM_WIN_DEVTOOLS", "").strip().lower() == "port" else "pipe"
    log(f"launcher started: {binary} (DevTools {transport}, primary={is_primary})")
    cdp: Cdp | WsCdp | None = None
    try:
        try:
            if sys.platform == "win32":
                app, cdp = _launch_windows(binary, sys.argv[1:])
            else:
                app, cdp = _launch_posix(binary, sys.argv[1:])
        except FileNotFoundError:
            log(f"Antigravity binary not found at {binary}; set ANTIGRAVITY_BIN and retry.")
            return 1

        def forward_signal(sig: int, _frame) -> None:
            try:
                if os.name == "nt":
                    app.terminate()
                else:
                    app.send_signal(sig)
            except (ProcessLookupError, OSError):
                pass

        sigs = [signal.SIGTERM, signal.SIGINT]
        if hasattr(signal, "SIGHUP"):
            sigs.append(signal.SIGHUP)
        for sig in sigs:
            signal.signal(sig, forward_signal)

        if cdp is None:
            if is_primary:
                rc = app.poll()
                if rc == 0:
                    log(EARLY_EXIT_MSG, color="33")
                elif rc is not None:
                    log(f"Antigravity exited with code {rc}.", color="31")
                else:
                    log("DevTools connection timed out.", color="33")
            return app.wait()

        atom = Atom(cdp)
        try:
            atom.start()
        except OSError:
            pass  # app exited immediately (already running); fall through to wait()

        read_sel = cdp.read_selectable()
        write_sel = cdp.write_selectable()
        last_poll = 0.0
        saw_cdp = False
        while True:
            if app.poll() is not None:
                break
            rlist: list = [read_sel]
            if notify_sock is not None:
                rlist.append(notify_sock)
            wlist = [write_sel] if cdp.has_pending_write() else []
            try:
                readable, writable, _ = select.select(rlist, wlist, [], POLL_SEC)
            except InterruptedError:
                continue

            if write_sel in writable:
                try:
                    cdp.flush()
                except OSError:
                    break

            if read_sel in readable:
                try:
                    msgs = cdp.read()
                except OSError:
                    msgs = None
                if msgs is None:
                    break  # app closed the channel: it is exiting
                if msgs:
                    saw_cdp = True
                for msg in msgs:
                    try:
                        atom.handle(msg)
                    except Exception as e:  # never let a bad message take the app's pipe down
                        log(f"ignored message: {e!r}")
                try:
                    cdp.flush()
                except OSError:
                    break

            woke = False
            if notify_sock is not None and notify_sock in readable:
                while True:
                    try:
                        notify_sock.recv(1024)
                        woke = True
                    except BlockingIOError:
                        break
                    except OSError:
                        break

            if woke or time.monotonic() - last_poll >= POLL_SEC:
                last_poll = time.monotonic()
                try:
                    atom.poll(force=woke)
                except OSError:
                    break
                except Exception as e:
                    log(f"state poll failed: {e!r}")
        rc = app.wait()
        if is_primary and not saw_cdp and rc == 0:
            log(EARLY_EXIT_MSG, color="33")
        return rc
    finally:
        if cdp is not None:
            cdp.close()
        if notify_sock is not None:
            notify_sock.close()
        if sock_path is not None:
            sock_path.unlink(missing_ok=True)
        if port_path is not None:
            port_path.unlink(missing_ok=True)
        if is_primary:
            _release_lock(lock_file)
        lock_file.close()


if __name__ == "__main__":
    sys.exit(main())
