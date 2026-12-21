import http.server
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import atom_hook  # noqa: E402
import atom_launch  # noqa: E402
from tools import trigger_state  # noqa: E402

_REAL_HOME = atom_launch.HOME
_TEST_HOME: tempfile.TemporaryDirectory | None = None


def setUpModule() -> None:
    # log() appends to HOME/launcher.log: keep tests out of the user's real ~/.antigravity-atom.
    global _TEST_HOME
    _TEST_HOME = tempfile.TemporaryDirectory()
    atom_launch.HOME = Path(_TEST_HOME.name)


def tearDownModule() -> None:
    atom_launch.HOME = _REAL_HOME
    if _TEST_HOME is not None:
        _TEST_HOME.cleanup()


@unittest.skipIf(os.name == "nt", "Cdp reads raw pipe fds (POSIX); Windows bridges them via SocketCdp (WindowsPipeTests)")
class CdpTests(unittest.TestCase):
    def test_read_partial_multi_and_malformed(self) -> None:
        app_to_py_r, app_to_py_w = os.pipe()
        py_to_app_r, py_to_app_w = os.pipe()
        try:
            cdp = atom_launch.Cdp(py_to_app_w, app_to_py_r)
            os.write(app_to_py_w, b'{"id":1,"result":{}}\0bad-json\0{"method":"Foo"')
            msgs = cdp.read()
            self.assertEqual(msgs, [{"id": 1, "result": {}}])

            os.write(app_to_py_w, b',"params":{"x":2}}\0')
            msgs = cdp.read()
            self.assertEqual(msgs, [{"method": "Foo", "params": {"x": 2}}])

            os.close(app_to_py_w)
            app_to_py_w = -1
            self.assertIsNone(cdp.read())
        finally:
            for fd in (app_to_py_r, app_to_py_w, py_to_app_r, py_to_app_w):
                if fd >= 0:
                    os.close(fd)

    def test_nonblocking_write_buffering_and_flush(self) -> None:
        app_to_py_r, app_to_py_w = os.pipe()
        py_to_app_r, py_to_app_w = os.pipe()
        try:
            os.set_blocking(py_to_app_r, False)
            cdp = atom_launch.Cdp(py_to_app_w, app_to_py_r)
            big = "x" * 200_000
            cdp.send("Runtime.evaluate", {"expression": big})
            self.assertTrue(cdp.has_pending_write())

            received = bytearray()
            while cdp.has_pending_write():
                while True:
                    try:
                        chunk = os.read(py_to_app_r, 65536)
                    except BlockingIOError:
                        break
                    if not chunk:
                        break
                    received.extend(chunk)
                cdp.flush()

            while True:
                try:
                    chunk = os.read(py_to_app_r, 65536)
                except BlockingIOError:
                    break
                if not chunk:
                    break
                received.extend(chunk)

            self.assertFalse(cdp.has_pending_write())
            decoded = json.loads(bytes(received).rstrip(b"\0"))
            self.assertEqual(decoded["method"], "Runtime.evaluate")
            self.assertEqual(decoded["params"]["expression"], big)
        finally:
            for fd in (app_to_py_r, app_to_py_w, py_to_app_r, py_to_app_w):
                os.close(fd)


class StateReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / "convs").mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_conv(self, name: str, state: str, ts: float, mood: str | None = None) -> Path:
        p = self.home / "convs" / f"{name}.json"
        data = {"state": state, "ts": ts}
        if mood is not None:
            data["mood"] = mood
        p.write_text(json.dumps(data))
        return p

    def test_ignores_pre_startup_state_and_reaction(self) -> None:
        now = time.time()
        self._write_conv("old", "typing", now - 5)
        (self.home / "emotion.json").write_text(json.dumps({"emotion": "happy", "ts": now - 2}))
        sr = atom_launch.StateReader(self.home)
        sr.started = now
        self.assertEqual(sr.base(force=True), "idle")
        self.assertIsNone(sr.reaction(force=True))

    def test_multi_conv_precedence_and_distinct_stale_timeouts(self) -> None:
        now = time.time()
        sr = atom_launch.StateReader(self.home)
        sr.started = now - 1000

        # typing older than 180s is stale; thinking 200s old is still active
        self._write_conv("c1", "typing", now - 200)
        self._write_conv("c2", "thinking", now - 200)
        self.assertEqual(sr.base(force=True), "thinking")

        # newer typing wins
        self._write_conv("c1", "typing", now - 1)
        self.assertEqual(sr.base(force=True), "typing")

    def test_sleep_and_watching_state(self) -> None:
        now = time.time()
        sr = atom_launch.StateReader(self.home)
        sr.started = now - (atom_launch.SLEEP_AFTER_SEC + 50)
        self._write_conv("c1", "idle", now - (atom_launch.SLEEP_AFTER_SEC + 20))
        self.assertEqual(sr.base(force=True), "closed")

        # watching stays active past SLEEP_AFTER_SEC up to THINKING_STALE_SEC
        self._write_conv("c2", "watching", now - (atom_launch.SLEEP_AFTER_SEC + 10))
        self.assertEqual(sr.base(force=True), "watching")

    def test_short_vs_long_stale_timeouts_for_new_busy_states(self) -> None:
        now = time.time()
        sr = atom_launch.StateReader(self.home)
        sr.started = now - 1000
        self._write_conv("c1", "exploring", now - 200)
        self._write_conv("c2", "working", now - 200)
        self.assertEqual(sr.base(force=True), "working")

    def test_sustained_turn_mood_preserves_busy_base_until_cleared(self) -> None:
        now = time.time()
        sr = atom_launch.StateReader(self.home)
        sr.started = now - 100

        self._write_conv("c1", "thinking", now - 2, mood="angry")
        self.assertEqual(sr.base(force=True), "thinking")
        self.assertEqual(sr.mood(force=True), "angry")

        self._write_conv("c1", "typing", now - 1, mood="angry")
        self.assertEqual(sr.base(force=True), "typing")
        self.assertEqual(sr.mood(force=True), "angry")

        self._write_conv("c1", "idle", now)
        self.assertEqual(sr.base(force=True), "idle")
        self.assertIsNone(sr.mood(force=True))

        self._write_conv("c2", "working", now + 1, mood="sad")
        self.assertEqual(sr.base(force=True), "working")
        self.assertEqual(sr.mood(force=True), "sad")

        # Non-busy conv with leftover mood does not stay moody once idle
        self._write_conv("c2", "idle", now + 2, mood="angry")
        self.assertEqual(sr.base(force=True), "idle")
        self.assertIsNone(sr.mood(force=True))

    def test_mtime_cache_avoids_rereading_unchanged_files(self) -> None:
        now = time.time()
        sr = atom_launch.StateReader(self.home)
        sr.started = now - 100
        p = self._write_conv("c1", "thinking", now - 10)
        ep = self.home / "emotion.json"
        ep.write_text(json.dumps({"emotion": "happy", "ts": now - 10}))
        # Backdate mtimes well past MTIME_GUARD_SEC so cache applies deterministically
        past = now - 10
        os.utime(p, (past, past))
        os.utime(ep, (past, past))
        os.utime(self.home / "convs", (past, past))

        base, mood, react = sr.snapshot()
        self.assertEqual(base, "thinking")
        self.assertIsNone(mood)
        self.assertIsNone(react)  # 10s old >= 10s limit

        with mock.patch.object(atom_launch, "read_json", side_effect=AssertionError("unexpected disk read")):
            base2, mood2, react2 = sr.snapshot()
            self.assertEqual(base2, "thinking")
            self.assertIsNone(mood2)
            self.assertIsNone(react2)

    def test_limit_info_tracks_and_expires_models(self) -> None:
        now = time.time()
        sr = atom_launch.StateReader(self.home)
        (self.home / "limits.json").write_text(json.dumps({
            "activeModel": "gemini-3-pro",
            "activeKey": "gemini-3-pro",
            "models": {
                "gemini-3-pro": {"name": "gemini-3-pro", "limited": True, "ts": now, "until": now + 3600},
                "old-model": {"name": "old-model", "limited": True, "ts": now - 999, "until": now - 10},
            },
        }))
        lim = sr.limit_info(force=True)
        self.assertEqual(lim["activeModel"], "gemini-3-pro")
        self.assertTrue(lim["activeLimited"])
        self.assertEqual(lim["limitedModels"], ["gemini-3-pro"])

        (self.home / "limits.json").write_text(json.dumps({
            "activeModel": "gemini-3-flash",
            "activeKey": "gemini-3-flash",
            "models": {
                "gemini-3-pro": {"name": "gemini-3-pro", "limited": True, "ts": now, "until": now + 3600},
            },
        }))
        lim2 = sr.limit_info(force=True)
        self.assertEqual(lim2["activeModel"], "gemini-3-flash")
        self.assertFalse(lim2["activeLimited"])
        self.assertEqual(lim2["limitedModels"], ["gemini-3-pro"])

    def test_swarm_info_tracks_active_workers_and_despawns_on_idle(self) -> None:
        now = time.time()
        sr = atom_launch.StateReader(self.home)
        sr.started = now - 100

        (self.home / "convs" / "parent.json").write_text(json.dumps({
            "state": "delegating", "ts": now - 5, "delegatedTs": now - 5, "firstBusyTs": now - 10,
        }))
        (self.home / "convs" / "w2.json").write_text(json.dumps({
            "state": "exploring", "ts": now - 1, "firstBusyTs": now - 3,
        }))
        (self.home / "convs" / "w1.json").write_text(json.dumps({
            "state": "typing", "ts": now - 2, "firstBusyTs": now - 4,
        }))
        # Unrelated later idle conversation shouldn't count
        (self.home / "convs" / "other-idle.json").write_text(json.dumps({
            "state": "idle", "ts": now - 1,
        }))

        sw = sr.swarm_info(force=True)
        self.assertEqual(sw["count"], 2)
        self.assertEqual([w["id"] for w in sw["workers"]], ["w1", "w2"])
        self.assertEqual([w["state"] for w in sw["workers"]], ["typing", "exploring"])

        # Parent stops while workers keep running -> workers remain active
        (self.home / "convs" / "parent.json").write_text(json.dumps({
            "state": "idle", "ts": now - 2, "delegatedTs": now - 5,
        }))
        self.assertEqual(sr.swarm_info(force=True)["count"], 2)

        # Unrelated chat started well after parent stopped is NOT treated as a worker
        (self.home / "convs" / "unrelated.json").write_text(json.dumps({
            "state": "thinking", "ts": now + 20, "firstBusyTs": now + 20,
        }))
        self.assertEqual([w["id"] for w in sr.swarm_info(force=True)["workers"]], ["w1", "w2"])

        # exploring/typing workers must NOT expire at TYPING_STALE_SEC (180s) while still running
        old_sr = atom_launch.StateReader(self.home)
        old_sr.started = now - 500
        (self.home / "convs" / "parent.json").write_text(json.dumps({
            "state": "idle", "ts": now - 200, "delegatedTs": now - 250, "firstBusyTs": now - 260,
        }))
        (self.home / "convs" / "w1.json").write_text(json.dumps({
            "state": "typing", "ts": now - 220, "firstBusyTs": now - 240,
        }))
        (self.home / "convs" / "w2.json").write_text(json.dumps({
            "state": "exploring", "ts": now - 220, "firstBusyTs": now - 230,
        }))
        self.assertEqual([w["id"] for w in old_sr.swarm_info(force=True)["workers"]], ["w1", "w2"])
        old_sr = None

        # Workers send messages (main->w1, w1->w2, w2->main) and resolve outfits/errors
        (self.home / "convs" / "parent.json").write_text(json.dumps({
            "state": "idle", "ts": now - 2, "delegatedTs": now - 5, "msgTo": "w1", "msgTs": now - 1.5,
        }))
        (self.home / "convs" / "w1.json").write_text(json.dumps({
            "state": "typing", "ts": now - 1, "firstBusyTs": now - 4, "msgTo": "w2", "msgTs": now - 1.0,
            "model": "gemini-4-hydrogen-high", "errTs": now - 0.5,
        }))
        (self.home / "convs" / "w2.json").write_text(json.dumps({
            "state": "exploring", "ts": now - 0.5, "firstBusyTs": now - 3, "msgTo": "parent", "msgTs": now - 0.5,
            "model": "claude-sonnet-4.5",
        }))
        sw_info = sr.swarm_info(force=True)
        self.assertEqual([(m["from"], m["to"]) for m in sw_info["messages"]], [("main", "w1"), ("w1", "w2"), ("w2", "main")])
        self.assertEqual([w["variant"] for w in sw_info["workers"]], ["hydrogen", "neon"])
        self.assertEqual([w["err"] for w in sw_info["workers"]], [True, False])

        # Workers finish -> count returns to 0
        (self.home / "convs" / "w1.json").write_text(json.dumps({"state": "idle", "ts": now}))
        (self.home / "convs" / "w2.json").write_text(json.dumps({"state": "idle", "ts": now}))
        self.assertEqual(sr.swarm_info(force=True), {"count": 0, "workers": [], "messages": []})


class FakeCdp:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict, str | None, object]] = []
        self.pending: dict = {}
        self.next_id = 0

    def send(self, method: str, params: dict | None = None, session: str | None = None, then=None) -> None:
        self.next_id += 1
        if then:
            self.pending[self.next_id] = then
        self.sent.append((method, params or {}, session, self.next_id))


class AtomBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / "convs").mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _two_skin_assets(self) -> Path:
        assets = self.home / "assets"
        for skin in ("atom", "cyber"):
            sdir = assets / skin
            sdir.mkdir(parents=True)
            for st in ("idle", "listening"):
                (sdir / f"{st}.json").write_text(json.dumps({"w": 150, "h": 120, "cols": 1, "durations": [80], "loop": [0, 0]}))
                (sdir / f"{st}.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 ")
        return assets

    def _probe(self, atom: "atom_launch.Atom", cdp: FakeCdp, value) -> None:
        atom.last_resync["s1"] = time.monotonic() - (atom_launch.RESYNC_SEC + 1.0)
        cdp.sent.clear()
        atom.poll()
        probe = next(i for m, p, _, i in cdp.sent if m == "Runtime.evaluate" and p.get("expression", "").startswith("window.__atom?{n:"))
        cdp.sent.clear()
        atom.handle({"id": probe, "result": {"result": {"value": value}}})

    def test_skin_change_reregisters_the_reload_script(self) -> None:
        assets = self._two_skin_assets()
        atom_launch.save_prefs(self.home, {"skin": "atom"})
        cdp = FakeCdp()
        atom = atom_launch.Atom(cdp, state=atom_launch.StateReader(self.home), assets_dir=assets)
        atom.handle({"method": "Target.targetCreated",
                     "params": {"targetInfo": {"targetId": "t1", "type": "page", "url": "http://127.0.0.1:43210/"}}})
        attach_id = cdp.sent[-1][3]
        cdp.sent.clear()
        atom.handle({"id": attach_id, "result": {"sessionId": "s1"}})
        add_id = next(i for m, _, _, i in cdp.sent if m == "Page.addScriptToEvaluateOnNewDocument")
        first_probe = next(i for m, p, _, i in cdp.sent if p.get("expression", "").startswith("window.__atom?{n:"))
        atom.handle({"id": add_id, "result": {"identifier": "script-1"}})
        atom.handle({"id": first_probe, "result": {"result": {"value": {"n": "atom", "f": 1}}}})
        self._probe(atom, cdp, {"n": "cyber", "f": 0})  # user picked "cyber"
        removed = [p for m, p, s, _ in cdp.sent if m == "Page.removeScriptToEvaluateOnNewDocument"]
        self.assertEqual(removed, [{"identifier": "script-1"}])
        added = [p["source"] for m, p, s, _ in cdp.sent if m == "Page.addScriptToEvaluateOnNewDocument"]
        self.assertTrue(added and 'const DEFAULT_SKIN="cyber";' in added[-1])

    def test_attached_page_navigating_off_the_hub_is_detached(self) -> None:
        cdp = FakeCdp()
        atom = atom_launch.Atom(cdp, state=atom_launch.StateReader(self.home))
        atom.sessions["t1"] = "s1"
        atom.ready_sessions.add("s1")
        atom.handle({"method": "Target.targetInfoChanged",
                     "params": {"targetInfo": {"targetId": "t1", "type": "page", "url": "https://example.com/"}}})
        self.assertEqual([(m, p) for m, p, _, _ in cdp.sent], [("Target.detachFromTarget", {"sessionId": "s1"})])
        self.assertNotIn("t1", atom.sessions)
        self.assertNotIn("s1", atom.ready_sessions)

    def test_bootstrap_is_lightweight_and_on_demand_skin_works(self) -> None:
        cdp = FakeCdp()
        sr = atom_launch.StateReader(self.home)
        atom = atom_launch.Atom(cdp, state=sr)

        self.assertLess(len(atom.script.encode("utf-8")), atom_launch.BOOTSTRAP_MAX_BYTES)
        self.assertNotIn("data:image/webp", atom.script)
        self.assertNotIn("UklGR", atom.script)

        # Unrelated external page is ignored
        atom.handle({
            "method": "Target.targetCreated",
            "params": {"targetInfo": {"targetId": "ext", "type": "page", "url": "https://example.com/"}},
        })
        self.assertEqual(cdp.sent, [])

        # Localhost candidate attaches without Runtime.enable and installs bootstrap
        atom.handle({
            "method": "Target.targetCreated",
            "params": {"targetInfo": {"targetId": "t1", "type": "page", "url": "http://127.0.0.1:43210/"}},
        })
        self.assertEqual(cdp.sent[0][0], "Target.attachToTarget")
        attach_id = cdp.sent[0][3]
        atom.handle({"id": attach_id, "result": {"sessionId": "s1"}})

        s1_msgs = [(m, p, mid) for m, p, sess, mid in cdp.sent if sess == "s1"]
        self.assertEqual(
            [m for m, _, _ in s1_msgs],
            ["Page.addScriptToEvaluateOnNewDocument", "Runtime.evaluate", "Runtime.evaluate"],
        )
        self.assertNotIn("Runtime.enable", [m for m, _, _ in s1_msgs])
        self.assertNotIn("Runtime.addBinding", [m for m, _, _ in s1_msgs])
        self.assertEqual(atom.ready_sessions, set())

        # Localhost dev server that never mounts prompt bar returns null from needSkin()
        probe_id = s1_msgs[2][2]
        cdp.sent.clear()
        atom.handle({"id": probe_id, "result": {"result": {"value": None}}})
        self.assertEqual(atom.ready_sessions, set())
        self.assertEqual(cdp.sent, [])

        # Next poll probes unready session; once prompt bar mounts, needSkin() returns "atom"
        atom.poll(force=True)
        self.assertEqual(len(cdp.sent), 1)
        self.assertIn("needSkin()", cdp.sent[0][1]["expression"])
        probe2_id = cdp.sent[0][3]
        cdp.sent.clear()

        atom.handle({"id": probe2_id, "result": {"result": {"value": "atom"}}})
        self.assertEqual(atom.ready_sessions, {"s1"})
        evals = [p["expression"] for m, p, sess, _ in cdp.sent if m == "Runtime.evaluate" and sess == "s1"]
        self.assertTrue(any('__loadState("atom","idle",' in e and '"webp"' in e for e in evals))
        self.assertTrue(any('__loadState("atom","listening",' in e for e in evals))
        self.assertFalse(any('__loadState("atom","running",' in e for e in evals))
        self.assertTrue(any('setBase("idle")' in e for e in evals))
        self.assertTrue(any('setMood(null)' in e for e in evals))
        load_id = next(mid for m, p, _, mid in cdp.sent if '__loadState("atom","idle",' in p.get("expression", ""))
        atom.handle({"id": load_id, "result": {}})

        # Switching to "running" lazily pushes "running" right before setBase("running")
        cdp.sent.clear()
        (self.home / "convs" / "c1.json").write_text(json.dumps({"state": "running", "ts": time.time()}))
        atom.poll(force=True)
        evals = [p["expression"] for m, p, sess, _ in cdp.sent if m == "Runtime.evaluate" and sess == "s1"]
        self.assertTrue(any('__loadState("atom","running",' in e for e in evals))
        self.assertTrue(any('setBase("running")' in e for e in evals))

        # Triggering "angry" reaction lazily pushes "angry" right before react("angry", ...)
        cdp.sent.clear()
        (self.home / "emotion.json").write_text(json.dumps({"emotion": "angry", "ts": time.time()}))
        atom.poll(force=True)
        evals = [p["expression"] for m, p, sess, _ in cdp.sent if m == "Runtime.evaluate" and sess == "s1"]
        self.assertTrue(any('__loadState("atom","angry",' in e for e in evals))
        self.assertTrue(any('react("angry",' in e for e in evals))

        # Idle poll trickles one unloaded state from PRELOAD_ORDER at a time, then atom_lab.js
        cdp.sent.clear()
        atom.last_preload = time.monotonic() - (atom_launch.PRELOAD_INTERVAL_SEC + 1.0)
        atom.poll(force=False)
        evals = [p["expression"] for m, p, sess, _ in cdp.sent if m == "Runtime.evaluate" and sess == "s1"]
        self.assertEqual(len(evals), 1)
        self.assertIn('__loadState("atom","thinking",', evals[0])

        cdp.sent.clear()
        atom.last_preload = time.monotonic() - (atom_launch.PRELOAD_INTERVAL_SEC + 1.0)
        atom.poll(force=False)
        evals = [p["expression"] for m, p, sess, _ in cdp.sent if m == "Runtime.evaluate" and sess == "s1"]
        self.assertEqual(len(evals), 1)
        self.assertIn("__mountLab(", evals[0])
        self.assertIn("s1", atom.lab_sessions)

        # Sustained turn mood syncs setMood("angry") alongside normal working states until Stop/idle
        cdp.sent.clear()
        (self.home / "convs" / "c1.json").write_text(
            json.dumps({"state": "thinking", "mood": "angry", "ts": time.time() + 1})
        )
        atom.poll(force=True)
        evals = [p["expression"] for m, p, sess, _ in cdp.sent if m == "Runtime.evaluate" and sess == "s1"]
        self.assertTrue(any('setBase("thinking")' in e for e in evals))
        self.assertTrue(any('setMood("angry")' in e for e in evals))

        cdp.sent.clear()
        (self.home / "convs" / "c1.json").write_text(
            json.dumps({"state": "typing", "mood": "angry", "ts": time.time() + 2})
        )
        atom.poll(force=True)
        evals = [p["expression"] for m, p, sess, _ in cdp.sent if m == "Runtime.evaluate" and sess == "s1"]
        self.assertTrue(any('setBase("typing")' in e for e in evals))
        self.assertFalse(any("setMood" in e for e in evals))

        cdp.sent.clear()
        (self.home / "convs" / "c1.json").write_text(
            json.dumps({"state": "idle", "ts": time.time() + 3})
        )
        atom.poll(force=True)
        evals = [p["expression"] for m, p, sess, _ in cdp.sent if m == "Runtime.evaluate" and sess == "s1"]
        self.assertTrue(any('setBase("idle")' in e for e in evals))
        self.assertTrue(any('setMood(null)' in e for e in evals))

        # Reload simulation: resync probe after RESYNC_SEC detects empty skin and reloads core states
        atom.last_resync["s1"] = time.monotonic() - (atom_launch.RESYNC_SEC + 1.0)
        cdp.sent.clear()
        atom.poll()
        resync_id = cdp.sent[0][3]
        cdp.sent.clear()
        atom.handle({"id": resync_id, "result": {"result": {"value": "atom"}}})
        self.assertTrue(any('__loadState("atom","idle",' in p["expression"] for _, p, _, _ in cdp.sent))

        # CDP error response logs cleanly and pops callback
        called = []
        cdp.pending[99] = lambda res: called.append(res)
        with mock.patch.object(atom_launch, "log") as mock_log:
            atom.handle({"id": 99, "error": {"code": -32000, "message": "oops"}})
        self.assertEqual(called, [{}])
        mock_log.assert_called_once()

        # Detach cleans up sessions, ready_sessions, and probe tracking
        atom.handle({"method": "Target.detachedFromTarget", "params": {"sessionId": "s1"}})
        self.assertEqual(atom.sessions, {})
        self.assertEqual(atom.ready_sessions, set())
        self.assertEqual(atom.probing_sessions, set())

    def test_limit_sync_loads_closed_and_clears_on_model_switch(self) -> None:
        cdp = FakeCdp()
        sr = atom_launch.StateReader(self.home)
        atom = atom_launch.Atom(cdp, state=sr)
        atom.sessions["t1"] = "s1"
        atom.session_skin["s1"] = "atom"
        atom.loaded_states["s1"] = {"idle", "listening"}
        atom.ready_sessions.add("s1")

        now = time.time()
        (self.home / "limits.json").write_text(json.dumps({
            "activeModel": "gemini-3-pro",
            "activeKey": "gemini-3-pro",
            "models": {
                "gemini-3-pro": {"name": "gemini-3-pro", "limited": True, "ts": now, "until": now + 3600},
            },
        }))
        atom.poll(force=True)
        evals = [p["expression"] for m, p, sess, _ in cdp.sent if m == "Runtime.evaluate" and sess == "s1"]
        self.assertTrue(any('__loadState("atom","closed",' in e for e in evals))
        self.assertTrue(any('__atom.setLimit(' in e and '"activeLimited": true' in e for e in evals))

        cdp.sent.clear()
        (self.home / "limits.json").write_text(json.dumps({
            "activeModel": "gemini-3-flash",
            "activeKey": "gemini-3-flash",
            "models": {
                "gemini-3-pro": {"name": "gemini-3-pro", "limited": True, "ts": now, "until": now + 3600},
            },
        }))
        atom.poll(force=True)
        evals2 = [p["expression"] for m, p, sess, _ in cdp.sent if m == "Runtime.evaluate" and sess == "s1"]
        self.assertTrue(any('__atom.setLimit(' in e and '"activeLimited": false' in e for e in evals2))

    def test_generated_assets_have_valid_loop_metadata(self) -> None:
        self.assertEqual(len(atom_launch.STATES), 19)
        self.assertEqual(atom_launch.load_skin_names(), ["atom", "base-qt", "chibi", "mad-scientist", "neon-cat", "v2", "v2-wardrobe"])
        catalog = atom_launch.load_skin_catalog()
        self.assertEqual([(c["id"], c["name"], c["states"]) for c in catalog], [
            ("atom", "Atom", 19),
            ("base-qt", "base qt.", 19),
            ("v2", "Atom V2", 19),
            ("chibi", "Cozy Chibi", 19),
            ("v2-wardrobe", "Nobility Outfits", 19),
            ("neon-cat", "Atomic Neon Cat", 19),
            ("mad-scientist", "The Mad Scientist", 19),
        ])
        wardrobe_entry = next(c for c in catalog if c["id"] == "v2-wardrobe")
        self.assertEqual(wardrobe_entry["variants"], ["carbon", "neon", "hydrogen", "orchestrator"])
        asset_dirs = [ROOT / "assets" / s for s in ("atom", "base-qt", "v2", "chibi", "v2-wardrobe", "neon-cat", "mad-scientist")]
        asset_dirs.extend(ROOT / "assets" / "v2-wardrobe" / "variants" / v for v in ("neon", "hydrogen", "orchestrator"))
        for assets in asset_dirs:
            for state in atom_launch.STATES:
                meta_path = assets / f"{state}.json"
                webp_path = assets / f"{state}.webp"
                self.assertTrue(meta_path.is_file(), f"missing {meta_path}")
                self.assertTrue(webp_path.is_file(), f"missing {webp_path}")
                meta = json.loads(meta_path.read_text())
                self.assertEqual((meta["w"], meta["h"]), (150, 120))
                n = len(meta["durations"])
                self.assertGreater(n, 0)
                self.assertIn("loop", meta)
                lo, hi = meta["loop"]
                self.assertGreaterEqual(lo, 0)
                self.assertLessEqual(lo, hi)
                self.assertLess(hi, n)
                if state in ("angry", "sad"):
                    self.assertEqual(n, 42)
                    self.assertEqual([lo, hi], [6, 35])
                elif state == "dance":
                    self.assertEqual(n, 40)
                    self.assertEqual([lo, hi], [5, 34])
                    self.assertEqual(meta["durations"][0], 65)

    def test_lab_catalog_preview_and_skin_switch_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / "assets"
            for skin, extra in (("atom", None), ("cyber", {"name": "Cyber Atom", "tagline": "Neon visor", "accent": "#22d3ee"})):
                sdir = assets / skin
                sdir.mkdir(parents=True)
                for st in ("idle", "listening"):
                    (sdir / f"{st}.json").write_text(json.dumps({"w": 150, "h": 120, "cols": 1, "durations": [80], "loop": [0, 0]}))
                    (sdir / f"{st}.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 ")
                if extra:
                    (sdir / "skin.json").write_text(json.dumps(extra))

            catalog = atom_launch.load_skin_catalog(assets)
            self.assertEqual([c["id"] for c in catalog], ["atom", "cyber"])
            self.assertEqual(catalog[1]["name"], "Cyber Atom")
            self.assertEqual(catalog[1]["tagline"], "Neon visor")
            self.assertEqual(catalog[1]["states"], 2)

            lab_js = atom_launch.build_lab_script(assets)
            self.assertIn('"Cyber Atom"', lab_js)

            cdp = FakeCdp()
            sr = atom_launch.StateReader(self.home)
            atom = atom_launch.Atom(cdp, state=sr, assets_dir=assets)
            atom.sessions["t1"] = "s1"
            atom.ready_sessions.add("s1")
            atom.session_skin["s1"] = "atom"
            atom.loaded_states["s1"] = {"idle", "listening"}

            # Page opened Atom Lab while lab wasn't mounted and "cyber" preview was missing
            atom.last_resync["s1"] = time.monotonic() - (atom_launch.RESYNC_SEC + 1.0)
            atom.poll()
            probe_id = cdp.sent[0][3]
            cdp.sent.clear()
            atom.handle({"id": probe_id, "result": {"result": {"value": {"lab": True, "previews": ["cyber"]}}}})
            evals = [p["expression"] for _, p, _, _ in cdp.sent]
            self.assertTrue(any("__mountLab(" in e for e in evals))
            self.assertTrue(any('__loadState("cyber","idle",' in e and ",true)" in e for e in evals))

            # User switches active skin to "cyber": idle preview isn't re-pushed, listening + __markSynced are
            atom.last_resync["s1"] = time.monotonic() - (atom_launch.RESYNC_SEC + 1.0)
            cdp.sent.clear()
            atom.poll()
            probe2_id = cdp.sent[0][3]
            cdp.sent.clear()
            atom.handle({"id": probe2_id, "result": {"result": {"value": "cyber"}}})
            evals2 = [p["expression"] for m, p, _, _ in cdp.sent if m == "Runtime.evaluate"]
            # The reload script is re-registered so a page reload boots "cyber" too
            newdoc = [p["source"] for m, p, _, _ in cdp.sent if m == "Page.addScriptToEvaluateOnNewDocument"]
            self.assertTrue(newdoc and 'const DEFAULT_SKIN="cyber";' in newdoc[-1])
            self.assertFalse(any('__loadState("cyber","idle",' in e for e in evals2))
            self.assertTrue(any('__loadState("cyber","listening",' in e for e in evals2))
            self.assertTrue(any('__atom.__markSynced("cyber")' in e for e in evals2))

            # Restarting Atom remembers "cyber" in prefs.json and inlines it as DEFAULT_SKIN
            self.assertEqual(atom_launch.load_prefs(self.home).get("skin"), "cyber")
            atom2 = atom_launch.Atom(FakeCdp(), state=atom_launch.StateReader(self.home), assets_dir=assets)
            self.assertEqual(atom2.saved_skin, "cyber")
            self.assertIn('const DEFAULT_SKIN="cyber";', atom2.script)

            # Switching back to "atom" updates prefs.json and build_bootstrap_script
            atom2.sessions["t1"] = "s2"
            atom2.ready_sessions.add("s2")
            atom2.last_resync["s2"] = time.monotonic() - (atom_launch.RESYNC_SEC + 1.0)
            atom2.poll()
            p_back = atom2.cdp.sent[0][3]
            atom2.handle({"id": p_back, "result": {"result": {"value": "atom"}}})
            self.assertEqual(atom_launch.load_prefs(self.home).get("skin"), "atom")
            self.assertEqual(atom2.saved_skin, "atom")


    def test_first_run_skin_is_v2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / "assets"
            for skin in ("atom", "v2"):
                sdir = assets / skin
                sdir.mkdir(parents=True)
                for st in ("idle", "listening"):
                    (sdir / f"{st}.json").write_text(json.dumps({"w": 150, "h": 120, "cols": 1, "durations": [80], "loop": [0, 0]}))
                    (sdir / f"{st}.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 ")
            atom = atom_launch.Atom(FakeCdp(), state=atom_launch.StateReader(self.home), assets_dir=assets)
            self.assertEqual(atom_launch.FIRST_RUN_SKIN, "v2")
            self.assertEqual(atom.first_skin, "v2")
            self.assertIsNone(atom.saved_skin)
            # The injected script uses the same first-run skin
            self.assertIn('const FIRST_SKIN = "v2";', (atom_launch.ROOT / "atom_inject.js").read_text(encoding="utf-8"))

            only_atom = Path(tmp) / "only"
            (only_atom / "atom").mkdir(parents=True)
            for st in ("idle", "listening"):
                (only_atom / "atom" / f"{st}.json").write_text(json.dumps({"w": 150, "h": 120, "cols": 1, "durations": [80], "loop": [0, 0]}))
                (only_atom / "atom" / f"{st}.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 ")
            atom2 = atom_launch.Atom(FakeCdp(), state=atom_launch.StateReader(self.home), assets_dir=only_atom)
            self.assertEqual(atom2.first_skin, "atom")

    def test_size_prefs_persist_across_restarts_and_skin_switches(self) -> None:
        assets = self._two_skin_assets()
        atom_launch.save_prefs(self.home, {"skin": "atom"})
        cdp = FakeCdp()
        atom = atom_launch.Atom(cdp, state=atom_launch.StateReader(self.home), assets_dir=assets)
        atom.handle({"method": "Target.targetCreated",
                     "params": {"targetInfo": {"targetId": "t1", "type": "page", "url": "http://127.0.0.1:43210/"}}})
        attach_id = cdp.sent[-1][3]
        cdp.sent.clear()
        atom.handle({"id": attach_id, "result": {"sessionId": "s1"}})
        add_id = next(i for m, _, _, i in cdp.sent if m == "Page.addScriptToEvaluateOnNewDocument")
        first_probe = next(i for m, p, _, i in cdp.sent if p.get("expression", "").startswith("window.__atom?{n:"))
        atom.handle({"id": add_id, "result": {"identifier": "script-1"}})
        atom.handle({"id": first_probe, "result": {"result": {"value": {"n": "atom", "sz": [1.0, 1.0], "f": 1}}}})

        # 1. User adjusts Main & Subagent sliders -> saved to prefs.json, script updated, reload script re-registered
        self._probe(atom, cdp, {"n": None, "sz": [1.5, 1.8], "f": 0})
        prefs = atom_launch.load_prefs(self.home)
        self.assertEqual(prefs, {"skin": "atom", "scale": 1.5, "subScale": 1.8})
        added = [p["source"] for m, p, _, _ in cdp.sent if m == "Page.addScriptToEvaluateOnNewDocument"]
        self.assertTrue(added and "const DEFAULT_SCALE=1.5;" in added[-1] and "const DEFAULT_SUB_SCALE=1.8;" in added[-1])

        # 2. Restarting Atom loads saved_scale and saved_sub_scale from prefs.json and inlines them
        atom2 = atom_launch.Atom(FakeCdp(), state=atom_launch.StateReader(self.home), assets_dir=assets)
        self.assertEqual(atom2.saved_scale, 1.5)
        self.assertEqual(atom2.saved_sub_scale, 1.8)
        self.assertIn("const DEFAULT_SCALE=1.5;", atom2.script)
        self.assertIn("const DEFAULT_SUB_SCALE=1.8;", atom2.script)

        # 3. Switching skin preserves scale and subScale in prefs.json
        atom2.sessions["t1"] = "s1"
        atom2.ready_sessions.add("s1")
        self._probe(atom2, atom2.cdp, {"n": "cyber", "sz": [1.5, 1.8], "f": 0})
        self.assertEqual(atom_launch.load_prefs(self.home), {"skin": "cyber", "scale": 1.5, "subScale": 1.8})

        # 4. A second open session reporting its unchanged [1.0, 1.0] does not clobber saved sizes
        atom2.sessions["t2"] = "s2"
        atom2.ready_sessions.add("s2")
        atom2.last_resync["s2"] = time.monotonic() - (atom_launch.RESYNC_SEC + 1.0)
        atom2.cdp.sent.clear()
        atom2.poll()
        p_s2 = next(
            i for m, p, s, i in atom2.cdp.sent
            if m == "Runtime.evaluate" and s == "s2" and p.get("expression", "").startswith("window.__atom?{n:")
        )
        atom2.handle({"id": p_s2, "result": {"result": {"value": {"n": None, "sz": [1.0, 1.0], "f": 1}}}})
        self.assertEqual(atom_launch.load_prefs(self.home), {"skin": "cyber", "scale": 1.5, "subScale": 1.8})

        # 5. Resetting sizes back to [1.0, 1.0] on s1 updates prefs.json to 1.0
        self._probe(atom2, atom2.cdp, {"n": None, "sz": [1.0, 1.0], "f": 0})
        self.assertEqual(atom_launch.load_prefs(self.home), {"skin": "cyber", "scale": 1.0, "subScale": 1.0})


class WsCdpTests(unittest.TestCase):
    def test_ws_framing_masking_ping_and_close(self) -> None:
        srv_sock, cli_sock = socket.socketpair()
        srv_sock.setblocking(False)
        try:
            ws = atom_launch.WsCdp(cli_sock)
            ws.send("Target.setDiscoverTargets", {"discover": True})
            self.assertFalse(ws.has_pending_write())

            # Read masked client frame from server socket and decode it
            raw = srv_sock.recv(4096)
            self.assertEqual(raw[0], 0x81)
            self.assertTrue(raw[1] & 0x80)
            length = raw[1] & 0x7F
            mask = raw[2:6]
            payload = atom_launch._xor_mask(mask, raw[6 : 6 + length])
            self.assertEqual(json.loads(payload)["method"], "Target.setDiscoverTargets")

            # Server sends unmasked >125-byte frame (126 extended length) + ping + fragmented text
            big_msg = json.dumps({"id": 1, "result": {"data": "a" * 200}}).encode()
            srv_sock.sendall(atom_launch._encode_ws_frame(0x1, big_msg, masked=False))
            srv_sock.sendall(atom_launch._encode_ws_frame(0x9, b"hi", masked=False))
            # Fragmented JSON frame (FIN=0 text + FIN=1 continuation)
            f1 = bytearray(atom_launch._encode_ws_frame(0x1, b'{"method":"Ping"', masked=False))
            f1[0] &= 0x7F  # FIN=0
            f2 = atom_launch._encode_ws_frame(0x0, b',"params":{}}', masked=False)
            srv_sock.sendall(bytes(f1) + f2)

            msgs = ws.read()
            self.assertEqual(msgs, [
                {"id": 1, "result": {"data": "a" * 200}},
                {"method": "Ping", "params": {}},
            ])

            # Verify pong reply was emitted automatically
            pong = srv_sock.recv(64)
            self.assertEqual(pong[0], 0x8A)
            self.assertEqual(atom_launch._xor_mask(pong[2:6], pong[6:8]), b"hi")

            # Server close returns None cleanly
            srv_sock.sendall(atom_launch._encode_ws_frame(0x8, struct.pack("!H", 1000), masked=False))
            self.assertIsNone(ws.read())
        finally:
            srv_sock.close()
            cli_sock.close()


class DiscoverWsUrlTests(unittest.TestCase):
    def test_discovery_ignores_configured_proxy(self) -> None:
        ws_url = "ws://127.0.0.1:9/devtools/browser/x"
        proxy_hits: list[str] = []

        class VersionHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/json/version":
                    body = json.dumps({"webSocketDebuggerUrl": ws_url}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *args):
                pass

        class ProxyHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                proxy_hits.append(self.path)
                body = b"not json"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        version_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), VersionHandler)
        proxy_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
        version_port = version_srv.server_address[1]
        proxy_url = f"http://127.0.0.1:{proxy_srv.server_address[1]}"
        for srv in (version_srv, proxy_srv):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            app = mock.Mock()
            app.poll.return_value = None
            with mock.patch.dict(os.environ, {"http_proxy": proxy_url, "HTTP_PROXY": proxy_url}):
                # urllib only consults no_proxy when it is set; drop it so
                # the proxy env above is the only influence on routing.
                os.environ.pop("no_proxy", None)
                os.environ.pop("NO_PROXY", None)
                got = atom_launch._discover_ws_url(version_port, app, timeout=2.0)
            self.assertEqual(got, ws_url)
            self.assertEqual(proxy_hits, [])
        finally:
            version_srv.shutdown()
            version_srv.server_close()
            proxy_srv.shutdown()
            proxy_srv.server_close()


class WindowsPipeTests(unittest.TestCase):
    """The Windows --remote-debugging-pipe path: no TCP DevTools port."""

    def test_ws_connect_refuses_non_loopback_hosts(self) -> None:
        with self.assertRaises(OSError):
            atom_launch.ws_connect("ws://192.0.2.10:9222/devtools/browser/x")

    def test_crt_fd_block_layout(self) -> None:
        import ctypes

        width = ctypes.sizeof(ctypes.c_void_p)
        block = atom_launch.crt_fd_block([None, None, None, 0x111, 0x222])
        self.assertEqual(len(block), 4 + 5 + 5 * width)
        self.assertEqual(struct.unpack("<i", block[:4])[0], 5)
        self.assertEqual(list(block[4:9]), [0, 0, 0, 0x09, 0x09])  # FOPEN | FPIPE
        fmt = "<5Q" if width == 8 else "<5I"
        handles = struct.unpack(fmt, block[9:])
        self.assertEqual(handles[3:], (0x111, 0x222))
        self.assertEqual(handles[0], (1 << (8 * width)) - 1)  # INVALID_HANDLE_VALUE

    def test_socket_cdp_round_trip_over_a_bridged_pipe(self) -> None:
        to_r, to_w = os.pipe()
        from_r, from_w = os.pipe()
        cdp = atom_launch.bridge_pipe(from_r, to_w)
        try:
            cdp.send("Target.setDiscoverTargets", {"discover": True})
            got = b""
            while not got.endswith(b"\0"):
                got += os.read(to_r, 4096)
            self.assertEqual(json.loads(got[:-1])["method"], "Target.setDiscoverTargets")
            os.write(from_w, json.dumps({"id": 1, "result": {}}).encode() + b"\0")
            msgs: list = []
            deadline = time.monotonic() + 5
            while not msgs and time.monotonic() < deadline:
                msgs = cdp.read() or []
                time.sleep(0.01)
            self.assertEqual(msgs, [{"id": 1, "result": {}}])
            os.close(from_w)
            deadline = time.monotonic() + 5
            res: list | None = []
            while res is not None and time.monotonic() < deadline:
                res = cdp.read()
                time.sleep(0.01)
            self.assertIsNone(res)  # app closed its end -> channel EOF
        finally:
            cdp.close()
            os.close(to_r)

    @unittest.skipUnless(sys.platform == "win32", "Windows-only CreateProcess path")
    def test_child_gets_devtools_pipe_on_fds_3_and_4(self) -> None:
        # Stands in for Chromium: the C runtime maps lpReserved2 to fds 3/4.
        child = (
            "import os,json\n"
            "buf=b''\n"
            "while not buf.endswith(b'\\0'):\n"
            "    c=os.read(3,4096)\n"
            "    if not c: raise SystemExit(2)\n"
            "    buf+=c\n"
            "m=json.loads(buf[:-1])\n"
            "os.write(4,json.dumps({'id':m['id'],'result':{'echo':m['method']}}).encode()+b'\\0')\n"
        )
        app, read_fd, write_fd = atom_launch.spawn_with_pipe_fds([sys.executable, "-I", "-c", child])
        cdp = atom_launch.bridge_pipe(read_fd, write_fd)
        try:
            cdp.send("Browser.getVersion")
            msgs: list = []
            deadline = time.monotonic() + 15
            while not msgs and time.monotonic() < deadline:
                msgs = cdp.read() or []
                time.sleep(0.02)
            self.assertEqual(msgs, [{"id": 1, "result": {"echo": "Browser.getVersion"}}])
            self.assertEqual(app.wait(15), 0)
        finally:
            app.terminate()
            cdp.close()

    @unittest.skipUnless(sys.platform == "win32", "Windows-only CreateProcess path")
    def test_spawn_missing_binary_raises_file_not_found(self) -> None:
        with self.assertRaises(FileNotFoundError):
            atom_launch.spawn_with_pipe_fds([str(ROOT / "no-such-antigravity.exe")])


class HousekeepingTests(unittest.TestCase):
    def test_prune_temp_files_and_launcher_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "convs").mkdir()
            now = time.time()
            old = home / "convs" / ".c1.json.42.tmp"
            fresh = home / ".limits.json.43.tmp"
            keep = home / "convs" / "c1.json"
            for p in (old, fresh, keep):
                p.write_text("{}")
            os.utime(old, (now - 2 * 86400, now - 2 * 86400))
            os.utime(keep, (now - 2 * 86400, now - 2 * 86400))
            self.assertEqual(atom_launch.prune_temp_files(home, now), 1)
            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists() and keep.exists())

            with mock.patch.object(atom_launch, "HOME", home), mock.patch.object(sys, "stderr", None):
                atom_launch.log("launcher started: test")
            self.assertIn("launcher started: test", (home / "launcher.log").read_text(encoding="utf-8"))


class PreviewToolsTests(unittest.TestCase):
    def test_resolve_model_variant_and_live_wardrobe_switching(self) -> None:
        variants = ["carbon", "neon", "hydrogen", "orchestrator"]
        self.assertEqual(atom_launch.resolve_model_variant("Carbon (Heavy)", variants, "carbon"), "carbon")
        self.assertEqual(atom_launch.resolve_model_variant("Neon", variants, "carbon"), "neon")
        self.assertEqual(atom_launch.resolve_model_variant("Hydrogen 1.5", variants, "carbon"), "hydrogen")
        self.assertEqual(atom_launch.resolve_model_variant("Orchestrator", variants, "carbon"), "orchestrator")
        self.assertEqual(atom_launch.resolve_model_variant("gemini-3-flash", variants, "carbon"), "hydrogen")
        self.assertEqual(atom_launch.resolve_model_variant("claude-sonnet-4", variants, "carbon"), "neon")
        self.assertEqual(atom_launch.resolve_model_variant("claude-opus", variants, "carbon"), "carbon")
        self.assertEqual(atom_launch.resolve_model_variant("auto-planner", variants, "carbon"), "orchestrator")
        self.assertEqual(atom_launch.resolve_model_variant("", variants, "carbon"), "carbon")

        import base64
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / "assets"
            wdir = assets / "v2-wardrobe"
            raw_bytes = {
                v: b"RIFF00" + tag.encode() + b"00WEBPVP8 "
                for v, tag in (("carbon", "CARB"), ("neon", "NEON"), ("hydrogen", "HYDR"), ("orchestrator", "ORCH"))
            }
            for v, payload in raw_bytes.items():
                vdir = wdir if v == "carbon" else (wdir / "variants" / v)
                vdir.mkdir(parents=True)
                for st in ("idle", "listening"):
                    (vdir / f"{st}.json").write_text(json.dumps({"w": 150, "h": 120, "cols": 1, "durations": [80], "loop": [0, 0]}))
                    (vdir / f"{st}.webp").write_bytes(payload)
            b64 = {v: base64.b64encode(p).decode() for v, p in raw_bytes.items()}
            (wdir / "skin.json").write_text(json.dumps({
                "name": "Atom V2 Wardrobe",
                "tagline": "Per-model outfits",
                "accent": "#fbbf24",
                "defaultVariant": "carbon",
                "variants": variants,
            }))

            lab_js = atom_launch.build_lab_script(assets)
            self.assertIn('"variants":', lab_js)

            cdp = FakeCdp()
            home = Path(tmp) / "home"
            (home / "convs").mkdir(parents=True)
            sr = atom_launch.StateReader(home)
            atom = atom_launch.Atom(cdp, state=sr, assets_dir=assets)
            atom.sessions["t1"] = "s1"

            # Initial sync picks up activeSkin="v2-wardrobe" and defaults to "carbon"
            atom.probe_session("s1")
            p1 = cdp.sent[0][3]
            cdp.sent.clear()
            atom.handle({"id": p1, "result": {"result": {"value": "v2-wardrobe"}}})
            self.assertEqual(atom.session_variant["s1"], "carbon")
            evals1 = [p["expression"] for _, p, _, _ in cdp.sent]
            self.assertTrue(any('__loadState("v2-wardrobe","idle",' in e and b64["carbon"] in e for e in evals1))

            # UI model changes to Neon on resync -> triggers __resetSkin + neon idle sprite
            atom.last_resync["s1"] = time.monotonic() - (atom_launch.RESYNC_SEC + 1.0)
            cdp.sent.clear()
            atom.poll()
            self.assertIn("uiModel", cdp.sent[0][1]["expression"])
            p2 = cdp.sent[0][3]
            cdp.sent.clear()
            atom.handle({"id": p2, "result": {"result": {"value": {"n": None, "m": "Neon"}}}})
            self.assertEqual(atom.session_variant["s1"], "neon")
            evals2 = [p["expression"] for _, p, _, _ in cdp.sent]
            self.assertTrue(any('__resetSkin("v2-wardrobe")' in e for e in evals2))
            self.assertTrue(any('__loadState("v2-wardrobe","idle",' in e and b64["neon"] in e for e in evals2))

            # Hook / trigger_state --model changes activeModel to Orchestrator -> switches live!
            cdp.sent.clear()
            (home / "limits.json").write_text(json.dumps({
                "activeModel": "Orchestrator",
                "activeKey": "orchestrator",
                "models": {},
            }))
            atom.poll(force=True)
            self.assertEqual(atom.session_variant["s1"], "orchestrator")
            evals3 = [p["expression"] for _, p, _, _ in cdp.sent]
            self.assertTrue(any('__resetSkin("v2-wardrobe")' in e for e in evals3))
            self.assertTrue(any('__loadState("v2-wardrobe","idle",' in e and b64["orchestrator"] in e for e in evals3))

    def test_wardrobe_ui_orchestrator_survives_hook_model_hops_and_empty_probes(self) -> None:
        import base64
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / "assets"
            wdir = assets / "v2-wardrobe"
            variants = ["carbon", "neon", "hydrogen", "orchestrator"]
            raw_bytes = {}
            for v in variants:
                vdir = wdir if v == "carbon" else (wdir / "variants" / v)
                vdir.mkdir(parents=True)
                payload = f"webp-{v}".encode()
                raw_bytes[v] = payload
                for st in ("idle", "listening"):
                    (vdir / f"{st}.json").write_text(json.dumps({"w": 150, "h": 120, "cols": 1, "durations": [80], "loop": [0, 0]}))
                    (vdir / f"{st}.webp").write_bytes(payload)
            b64 = {v: base64.b64encode(p).decode() for v, p in raw_bytes.items()}
            (wdir / "skin.json").write_text(json.dumps({
                "name": "Nobility Outfits",
                "tagline": "Model-reactive rank attire",
                "accent": "#fbbf24",
                "defaultVariant": "carbon",
                "variants": variants,
            }))

            cdp = FakeCdp()
            home = Path(tmp) / "home"
            (home / "convs").mkdir(parents=True)
            sr = atom_launch.StateReader(home)
            atom = atom_launch.Atom(cdp, state=sr, assets_dir=assets)
            atom.sessions["t1"] = "s1"

            # 1. Initial probe already includes uiModel and loads "orchestrator" on first sync (no "carbon" flash)
            atom.probe_session("s1")
            p1 = cdp.sent[0][3]
            self.assertIn("uiModel", cdp.sent[0][1]["expression"])
            cdp.sent.clear()
            atom.handle({"id": p1, "result": {"result": {"value": {"n": "v2-wardrobe", "m": "Orchestrator", "f": True}}}})
            self.assertEqual(atom.session_ui_model["s1"], "Orchestrator")
            self.assertEqual(atom.session_variant["s1"], "orchestrator")
            evals1 = [p["expression"] for _, p, _, _ in cdp.sent]
            self.assertTrue(any('__loadState("v2-wardrobe","idle",' in e and b64["orchestrator"] in e for e in evals1))
            self.assertFalse(any(b64["carbon"] in e for e in evals1))

            # 2. Backend planner/executor hook hops (fromHook=True) must NOT override UI "Orchestrator"
            for model_name in ("gemini-4-carbon-medium", "gemini-3.8-flash"):
                cdp.sent.clear()
                (home / "limits.json").write_text(json.dumps({
                    "activeModel": model_name,
                    "activeKey": model_name,
                    "fromHook": True,
                    "models": {},
                }))
                atom.poll(force=True)
                self.assertEqual(atom.session_variant["s1"], "orchestrator")
                self.assertFalse(any('__resetSkin("v2-wardrobe")' in p["expression"] for _, p, _, _ in cdp.sent))

            # 3. Transient empty uiModel probe must NOT wipe out known "Orchestrator"
            atom.last_resync["s1"] = time.monotonic() - (atom_launch.RESYNC_SEC + 1.0)
            cdp.sent.clear()
            atom.poll(force=True)
            p2 = cdp.sent[0][3]
            cdp.sent.clear()
            atom.handle({"id": p2, "result": {"result": {"value": {"n": None, "m": "", "f": False}}}})
            self.assertEqual(atom.session_ui_model["s1"], "Orchestrator")
            self.assertEqual(atom.session_variant["s1"], "orchestrator")

            # 4. Manual trigger_state.set_model (fromHook absent) still switches immediately
            cdp.sent.clear()
            (home / "limits.json").write_text(json.dumps({
                "activeModel": "hydrogen",
                "activeKey": "hydrogen",
                "models": {},
            }))
            atom.poll(force=True)
            self.assertEqual(atom.session_variant["s1"], "hydrogen")

            # 5. Explicit UI picker change switches immediately
            atom.last_resync["s1"] = time.monotonic() - (atom_launch.RESYNC_SEC + 1.0)
            cdp.sent.clear()
            atom.poll(force=True)
            p3 = cdp.sent[0][3]
            cdp.sent.clear()
            atom.handle({"id": p3, "result": {"result": {"value": {"n": None, "m": "Carbon", "f": False}}}})
            self.assertEqual(atom.session_ui_model["s1"], "Carbon")
            self.assertEqual(atom.session_variant["s1"], "carbon")

    def test_trigger_state_supports_mood_flag_and_gallery_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orig_home = atom_hook.HOME
            atom_hook.HOME = tmp
            try:
                with mock.patch.object(atom_hook, "notify_launcher"):
                    trigger_state.trigger("typing", conv_id="p1", mood="angry")
                    conv = json.loads((Path(tmp) / "convs" / "p1.json").read_text())
                    self.assertEqual(conv["state"], "typing")
                    self.assertEqual(conv["mood"], "angry")

                    trigger_state.trigger("typing", conv_id="p1", mood="none")
                    conv2 = json.loads((Path(tmp) / "convs" / "p1.json").read_text())
                    self.assertEqual(conv2["state"], "typing")
                    self.assertNotIn("mood", conv2)

                    trigger_state.trigger("sad", conv_id="p1", mood="self")
                    conv3 = json.loads((Path(tmp) / "convs" / "p1.json").read_text())
                    self.assertEqual(conv3["state"], "thinking")
                    self.assertEqual(conv3["mood"], "sad")
            finally:
                atom_hook.HOME = orig_home
        self.assertTrue((ROOT / "tools" / "preview.html").is_file())

    def test_ensure_hooks_installed_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugins_dir = Path(tmp) / "plugins"
            first = atom_launch.ensure_hooks_installed(plugins_dir=plugins_dir)
            self.assertEqual(first, plugins_dir / "atom")
            assert first is not None
            if os.name == "nt":
                self.assertTrue((first / "hooks.json").is_file())
            else:
                self.assertTrue(first.is_symlink())
                self.assertEqual(first.resolve(), atom_launch.ROOT.resolve())
            second = atom_launch.ensure_hooks_installed(plugins_dir=plugins_dir)
            self.assertEqual(second, first)

    def test_sync_hook_copy_refreshes_stale_windows_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "atom"
            target.mkdir()
            # An older install: chosen interpreter, outdated hook and hooks.json.
            (target / "hooks.json").write_text('{"command": "py -3 -S -I ./atom_hook.py", "timeout": 5}')
            (target / "atom_hook.py").write_text("old")
            self.assertTrue(atom_launch.sync_hook_copy(atom_launch.ROOT, target))
            hooks = (target / "hooks.json").read_text()
            self.assertIn('"py -3 -S -I ./atom_hook.py PreToolUse || exit 0"', hooks)
            self.assertNotIn("python3", hooks)
            self.assertEqual((target / "atom_hook.py").read_bytes(), (atom_launch.ROOT / "atom_hook.py").read_bytes())
            self.assertTrue((target / "plugin.json").is_file())
            self.assertFalse(atom_launch.sync_hook_copy(atom_launch.ROOT, target))

    def test_trigger_state_limit_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orig_home = atom_hook.HOME
            atom_hook.HOME = tmp
            try:
                with mock.patch.object(atom_hook, "notify_launcher"):
                    trigger_state.set_limit("gemini-3-pro", True)
                    lim = json.loads((Path(tmp) / "limits.json").read_text())
                    self.assertIn("gemini-3-pro", lim["models"])
                    trigger_state.set_limit("gemini-3-pro", False)
                    lim2 = json.loads((Path(tmp) / "limits.json").read_text())
                    self.assertNotIn("gemini-3-pro", lim2["models"])
                    trigger_state.set_model("hydrogen")
                    lim3 = json.loads((Path(tmp) / "limits.json").read_text())
                    self.assertEqual(lim3["activeModel"], "hydrogen")
            finally:
                atom_hook.HOME = orig_home

    def test_notify_socket_permissions_owner_only(self) -> None:
        if not hasattr(socket, "AF_UNIX") or os.name == "nt":
            self.skipTest("AF_UNIX POSIX socket permissions only apply on POSIX")
        with tempfile.TemporaryDirectory() as tmp:
            sock, sock_path, _ = atom_launch._open_notify_socket(Path(tmp))
            try:
                assert sock is not None and sock_path is not None
                mode = sock_path.stat().st_mode & 0o777
                self.assertEqual(mode, 0o600)
            finally:
                if sock is not None:
                    sock.close()

    def test_log_with_none_stderr_does_not_raise(self) -> None:
        with mock.patch("sys.stderr", None):
            atom_launch.log("test message", color="33")

    def test_launch_warns_when_app_exits_early_without_cdp(self) -> None:
        mock_proc = mock.MagicMock()
        mock_proc.poll.return_value = 0
        mock_proc.wait.return_value = 0
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(atom_launch, "HOME", Path(tmp)), \
                 mock.patch("atom_launch.signal.signal"), \
                 mock.patch("atom_launch._launch_windows", return_value=(mock_proc, None)), \
                 mock.patch("atom_launch._launch_posix", return_value=(mock_proc, None)), \
                 mock.patch("atom_launch.ensure_hooks_installed", return_value=None), \
                 mock.patch("atom_launch._acquire_lock", return_value=True), \
                 mock.patch("atom_launch._open_notify_socket", return_value=(None, None, None)), \
                 mock.patch("atom_launch.log") as mock_log:
                ret = atom_launch.main()
                self.assertEqual(ret, 0)
                mock_log.assert_called_with(atom_launch.EARLY_EXIT_MSG, color="33")

    def test_atom_poll_lazily_injects_swarm_and_clears_when_done(self) -> None:
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "convs").mkdir()
            sr = atom_launch.StateReader(home)
            sr.started = now - 50
            cdp = FakeCdp()
            atom = atom_launch.Atom(cdp, state=sr)
            atom.ready_sessions.add("s1")
            atom.session_skin["s1"] = "atom"
            atom.loaded_states["s1"] = {"idle", "listening", "delegating", "thinking"}

            (home / "convs" / "p.json").write_text(json.dumps({
                "state": "delegating", "ts": now, "delegatedTs": now, "firstBusyTs": now,
            }))
            (home / "convs" / "w1.json").write_text(json.dumps({
                "state": "thinking", "ts": now, "firstBusyTs": now, "model": "gemini-4-hydrogen-high",
            }))
            atom.poll(force=True)

            exprs = [p["expression"] for m, p, s, _ in cdp.sent if m == "Runtime.evaluate" and s == "s1"]
            self.assertIn(atom.swarm_script, exprs)
            self.assertTrue(any("v2-wardrobe@orchestrator" in e for e in exprs))
            self.assertTrue(any("v2-wardrobe@hydrogen" in e for e in exprs))
            self.assertTrue(any("setSwarm" in e and '"count": 1' in e for e in exprs))

            # Clear worker -> sends count 0 without re-injecting swarm_script
            cdp.sent.clear()
            (home / "convs" / "w1.json").write_text(json.dumps({"state": "idle", "ts": now + 1}))
            (home / "convs" / "p.json").write_text(json.dumps({"state": "idle", "ts": now + 1}))
            atom.poll(force=True)
            exprs2 = [p["expression"] for m, p, s, _ in cdp.sent if m == "Runtime.evaluate" and s == "s1"]
            self.assertNotIn(atom.swarm_script, exprs2)
            self.assertTrue(any("setSwarm" in e and '"count": 0' in e for e in exprs2))

    def test_reinjects_bootstrap_if_window_atom_missing_after_startup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "convs").mkdir()
            sr = atom_launch.StateReader(home)
            cdp = FakeCdp()
            atom = atom_launch.Atom(cdp, state=sr)
            atom.sessions["t1"] = "s1"
            atom.last_inject["s1"] = time.monotonic() - 2.0

            atom.probe_session("s1")
            _, _, _, probe_id = cdp.sent[-1]
            cdp.sent.clear()
            cdp.pending.pop(probe_id)({"result": {"value": False}})

            methods = [m for m, _, s, _ in cdp.sent if s == "s1"]
            self.assertEqual(methods, ["Page.addScriptToEvaluateOnNewDocument", "Runtime.evaluate"])
            self.assertEqual(cdp.sent[1][1]["expression"], atom.script)

    def test_reload_clears_preview_loaded_and_same_page_switch_preserves_swarm(self) -> None:
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "convs").mkdir()
            (home / "convs" / "p.json").write_text(json.dumps({
                "state": "delegating", "ts": now, "delegatedTs": now, "firstBusyTs": now,
            }))
            (home / "convs" / "w1.json").write_text(json.dumps({
                "state": "working", "ts": now, "firstBusyTs": now,
            }))
            sr = atom_launch.StateReader(home)
            sr.started = now - 20
            cdp = FakeCdp()
            atom = atom_launch.Atom(cdp, state=sr)
            atom.sessions["t1"] = "s1"
            atom.ready_sessions.add("s1")
            atom.lab_sessions.add("s1")
            atom.swarm_sessions.add("s1")
            atom.session_skin["s1"] = "atom"
            atom.loaded_outfits["s1"] = {("orchestrator", "idle")}
            atom.preview_loaded["s1"] = {("atom", "idle"), ("chibi", "idle")}

            # Same-page skin switch (f=0) must NOT tear down live swarm or wipe loaded_outfits/lab_sessions
            atom.probe_session("s1")
            _, _, _, p1 = cdp.sent[-1]
            cdp.sent.clear()
            atom.handle({"id": p1, "result": {"result": {"value": {"n": "chibi", "f": 0}}}})
            self.assertIn("s1", atom.swarm_sessions)
            self.assertIn("s1", atom.lab_sessions)
            self.assertIn(("orchestrator", "idle"), atom.loaded_outfits.get("s1", set()))
            evals = [p["expression"] for m, p, s, _ in cdp.sent if m == "Runtime.evaluate" and s == "s1"]
            self.assertNotIn(atom.swarm_script, evals)

            # Page reload (f=1) must clear preview_loaded and re-send idle + re-mount swarm
            atom.probe_session("s1")
            _, _, _, p2 = cdp.sent[-1]
            cdp.sent.clear()
            atom.handle({"id": p2, "result": {"result": {"value": {"n": "atom", "f": 1}}}})
            evals2 = [p["expression"] for m, p, s, _ in cdp.sent if m == "Runtime.evaluate" and s == "s1"]
            self.assertTrue(any('__loadState("atom","idle",' in e for e in evals2))
            self.assertIn(atom.swarm_script, evals2)

            # Missing window.__atom (value=False) also clears preview_loaded and loaded_outfits
            atom.preview_loaded["s1"] = {("atom", "idle")}
            atom.loaded_outfits["s1"] = {("orchestrator", "idle")}
            atom.last_inject["s1"] = time.monotonic() - 2.0
            atom.probe_session("s1")
            _, _, _, p3 = cdp.sent[-1]
            atom.handle({"id": p3, "result": {"result": {"value": False}}})
            self.assertNotIn("s1", atom.preview_loaded)
            self.assertNotIn("s1", atom.loaded_outfits)

    def test_unrelated_parallel_conv_before_delegation_not_worker(self) -> None:
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            convs = home / "convs"
            convs.mkdir()
            sr = atom_launch.StateReader(home)
            sr.started = now - 100
            # Parent started turning at now-40, delegated at now-5
            (convs / "parent.json").write_text(json.dumps({
                "state": "delegating", "ts": now, "firstBusyTs": now - 40, "delegatedTs": now - 5,
            }))
            # Unrelated parallel chat started at now-20 (after firstBusyTs, before delegatedTs)
            (convs / "unrelated.json").write_text(json.dumps({
                "state": "typing", "ts": now, "firstBusyTs": now - 20,
            }))
            # Real child started at now-4
            (convs / "worker1.json").write_text(json.dumps({
                "state": "working", "ts": now, "firstBusyTs": now - 4,
            }))
            sw = sr.swarm_info(force=True)
            self.assertEqual([w["id"] for w in sw["workers"]], ["worker1"])

    def test_long_running_swarm_over_20_min_keeps_workers_and_blocks_unrelated(self) -> None:
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            convs = home / "convs"
            convs.mkdir()
            sr = atom_launch.StateReader(home)
            sr.started = now - 2000
            # Parent delegated 25 min ago (> THINKING_STALE_SEC=1200s) and is watching
            (convs / "parent.json").write_text(json.dumps({
                "state": "watching", "ts": now - 30, "delegatedTs": now - 1500, "firstBusyTs": now - 1510,
            }))
            (convs / "w_long.json").write_text(json.dumps({
                "state": "running", "ts": now - 5, "firstBusyTs": now - 1495,
            }))
            (convs / "w_wave2.json").write_text(json.dumps({
                "state": "thinking", "ts": now - 2, "firstBusyTs": now - 10,
            }))
            self.assertEqual([w["id"] for w in sr.swarm_info(force=True)["workers"]], ["w_long", "w_wave2"])

            # Parent went idle right after delegating 25 min ago: original worker stays active,
            # while a brand-new unrelated chat does not attach
            (convs / "parent.json").write_text(json.dumps({
                "state": "idle", "ts": now - 1498, "delegatedTs": now - 1500, "firstBusyTs": now - 1510,
            }))
            (convs / "unrelated_late.json").write_text(json.dumps({
                "state": "typing", "ts": now - 2, "firstBusyTs": now - 5,
            }))
            self.assertEqual([w["id"] for w in sr.swarm_info(force=True)["workers"]], ["w_long"])

    def test_native_swarm_reads_members_board_and_worker_transcript(self) -> None:
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            convs = home / "convs"
            convs.mkdir()
            brain = home / "brain"
            coord_id = "coord-1234"
            swarm_dir = brain / coord_id / ".system_generated" / "swarm"
            swarm_dir.mkdir(parents=True)
            (convs / f"{coord_id}.json").write_text(json.dumps({
                "state": "watching", "ts": now - 1, "model": "gemini-4-neon-high",
            }))

            # Create worker transcript showing read_file -> exploring
            w1_logs = brain / "w1-cid" / ".system_generated" / "logs"
            w1_logs.mkdir(parents=True)
            (w1_logs / "transcript.jsonl").write_text(
                json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "read_file"}]}) + "\n"
            )

            (swarm_dir / "members.json").write_text(json.dumps({
                "title": "Test Swarm",
                "members": {
                    "coordinator": {"conversation_id": coord_id, "role": "coordinator", "phase": "RUNNING", "wake_mode": "working", "killed": False, "model": "gemini-4-neon-high"},
                    "monitor": {"conversation_id": "mon-cid", "role": "worker", "phase": "RUNNING", "wake_mode": "mentions", "killed": False, "model": "gemini-4-neon-high"},
                    "reader-1": {"conversation_id": "w1-cid", "role": "worker", "phase": "RUNNING", "wake_mode": "working", "killed": False, "applied_model": "gemini-4-hydrogen-low"},
                    "reader-2": {"conversation_id": "w2-cid", "role": "worker", "phase": "RUNNING", "wake_mode": "mentions", "killed": False, "applied_model": "gemini-4-hydrogen-low"},
                    "dead-1": {"conversation_id": "d1-cid", "role": "worker", "phase": "KILLED", "wake_mode": "working", "killed": True, "applied_model": "gemini-4-hydrogen-low"},
                },
            }))
            ts_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 1))
            (swarm_dir / "board.jsonl").write_text(
                json.dumps({"seq": 1, "agent": "coordinator", "time": ts_str, "text": "@reader brief SECRET_BODY"}) + "\n"
                + json.dumps({"seq": 2, "agent": "reader-1", "time": ts_str, "text": "@reader-2 summary SECRET_BODY"}) + "\n"
                + json.dumps({"seq": 3, "agent": "reader-2", "time": ts_str, "text": "@coordinator [done] SECRET_BODY"}) + "\n"
            )

            sr = atom_launch.StateReader(home, brain_dir=brain)
            sr.started = now - 30
            sw = sr.swarm_info(force=True)
            self.assertEqual(sw["count"], 2)
            self.assertEqual([w["id"] for w in sw["workers"]], ["reader-1", "reader-2"])
            self.assertEqual([w["state"] for w in sw["workers"]], ["exploring", "watching"])
            self.assertEqual([w["variant"] for w in sw["workers"]], ["hydrogen", "hydrogen"])
            self.assertEqual(
                [(m["from"], m["to"]) for m in sw["messages"]],
                [("main", "reader-1"), ("reader-1", "reader-2"), ("reader-2", "main")],
            )
            self.assertNotIn("SECRET_BODY", json.dumps(sw))

            # Coordinator posts [done] and workers park -> swarm clears to 0
            (swarm_dir / "members.json").write_text(json.dumps({
                "title": "Test Swarm",
                "members": {
                    "coordinator": {"conversation_id": coord_id, "role": "coordinator", "phase": "RUNNING", "wake_mode": "working", "killed": False},
                    "reader-1": {"conversation_id": "w1-cid", "role": "worker", "phase": "RUNNING", "wake_mode": "mentions", "killed": False, "applied_model": "gemini-4-hydrogen-low"},
                    "reader-2": {"conversation_id": "w2-cid", "role": "worker", "phase": "RUNNING", "wake_mode": "mentions", "killed": False, "applied_model": "gemini-4-hydrogen-low"},
                },
            }))
            with open(swarm_dir / "board.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"seq": 4, "agent": "coordinator", "time": ts_str, "text": "[done] all finished"}) + "\n")
            sw_done = sr.swarm_info(force=True)
            self.assertEqual(sw_done["count"], 0)
            self.assertEqual(sw_done["workers"], [])

    def test_compacted_scripts_pass_node_check_and_cap(self) -> None:
        boot = atom_launch.build_bootstrap_script()
        self.assertLess(len(boot.encode("utf-8")), atom_launch.BOOTSTRAP_MAX_BYTES)
        for js in (boot, atom_launch.build_lab_script(), atom_launch.build_swarm_script()):
            subprocess.run(["node", "--check", "-"], input=js, text=True, encoding="utf-8", check=True)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux binary lookup")
class LinuxAppBinaryTests(unittest.TestCase):
    """Finding Antigravity when it was installed by hand, not by a package."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        real_check = atom_launch._is_app_binary
        # Only accept files inside this test's folder, so the machine's own install is ignored.
        self.patches = [
            mock.patch.object(Path, "home", return_value=self.home),
            mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.home / ".local" / "share"),
                                         "XDG_DATA_DIRS": str(self.tmp / "usr-share")}),
            mock.patch.object(atom_launch.shutil, "which", return_value=None),
            mock.patch.object(atom_launch, "_is_app_binary",
                              side_effect=lambda p: str(p).startswith(str(self.tmp)) and real_check(p)),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self._tmp.cleanup()

    def _exe(self, path: Path, body: str = "#!/bin/sh\n") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        path.chmod(0o755)
        return path

    def test_finds_extracted_archive(self) -> None:
        exe = self._exe(self.home / "Apps" / "Antigravity-2.30.0" / "antigravity")
        self.assertEqual(atom_launch._linux_app_binary(), str(exe))

    def test_reads_desktop_exec_and_skips_atom_entry(self) -> None:
        exe = self._exe(self.tmp / "my apps" / "AG" / "antigravity")
        apps = self.home / ".local" / "share" / "applications"
        apps.mkdir(parents=True)
        (apps / "antigravity.desktop").write_text(
            "[Desktop Entry]\nExec=python3 /x/atom_launch.py %U\nX-Atom-Mascot=true\n")
        (apps / "antigravity-manual.desktop").write_text(
            f'[Desktop Entry]\nExec=env ELECTRON_OZONE_PLATFORM_HINT=wayland "{exe}" %U\n')
        self.assertEqual(atom_launch._linux_app_binary(), str(exe))

    def test_skips_atom_wrapper_scripts(self) -> None:
        self._exe(self.home / "Antigravity" / "antigravity", "#!/bin/sh\nexec python3 ~/atom/atom_launch.py\n")
        self.assertEqual(atom_launch._linux_app_binary(), "/opt/Antigravity/antigravity")  # not found: default
        real = self._exe(self.home / "Antigravity-2.30" / "Antigravity")
        self.assertEqual(atom_launch._linux_app_binary(), str(real))


class InstallerAndMarketplaceTests(unittest.TestCase):
    def test_marketplace_manifest_and_readme_are_compliant(self) -> None:
        manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("name"), "atom")
        self.assertTrue(str(manifest.get("description") or "").strip())
        self.assertEqual(manifest.get("license"), "MIT")

        readme = (ROOT / ".antigravity-plugin" / "README.md").read_text(encoding="utf-8")
        self.assertIn("not affiliated with or endorsed by Google", readme)
        self.assertIn("https://antigravity.google/terms", readme)
        self.assertNotIn("atom_launch.py", readme)
        self.assertNotIn("install.sh", readme)
        self.assertNotIn("install.ps1", readme)

    def test_install_sh_does_not_copy_antigravity_icns(self) -> None:
        script = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertNotIn("Antigravity.app/Contents/Resources", script)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux desktop launcher tests")
    def test_install_sh_linux_default_separate_and_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            xdg_data = home / ".local" / "share"
            apps = xdg_data / "applications"
            plugins = home / ".gemini" / "config" / "plugins"
            env = {
                **os.environ,
                "HOME": str(home),
                "XDG_DATA_HOME": str(xdg_data),
                "ANTIGRAVITY_PLUGINS_DIR": str(plugins),
                "NO_COLOR": "1",
            }
            apps.mkdir(parents=True)
            main_desktop = apps / "antigravity.desktop"
            sep_desktop = apps / "antigravity-atom.desktop"
            sep_desktop.write_text("[Desktop Entry]\nName=Antigravity (Atom)\nX-Atom-Mascot=true\n", encoding="utf-8")

            # 1. Default install takes over antigravity.desktop and cleans up 1.2.2's antigravity-atom.desktop.
            res = subprocess.run(["bash", str(ROOT / "install.sh")], env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(main_desktop.is_file())
            self.assertFalse(sep_desktop.exists())
            content = main_desktop.read_text(encoding="utf-8")
            self.assertIn("Name=Antigravity\n", content)
            self.assertIn("(with Atom)", content)
            self.assertIn(f"Icon={ROOT / 'assets' / 'logo.png'}", content)
            self.assertIn("MimeType=x-scheme-handler/antigravity;", content)
            self.assertIn("X-Atom-Mascot=true", content)
            self.assertEqual((plugins / "atom").resolve(), ROOT.resolve())

            # 2. --separate-launcher adds antigravity-atom.desktop and restores stock Antigravity.
            res = subprocess.run(
                ["bash", str(ROOT / "install.sh"), "--separate-launcher"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(sep_desktop.is_file())
            self.assertFalse(main_desktop.exists())
            sep_content = sep_desktop.read_text(encoding="utf-8")
            self.assertIn("Name=Antigravity (Atom)\n", sep_content)
            self.assertIn("X-Atom-Mascot=true", sep_content)
            self.assertNotIn("MimeType=x-scheme-handler/antigravity;", sep_content)

            # 3. --replace-launcher compatibility alias restores antigravity.desktop and removes antigravity-atom.desktop.
            res = subprocess.run(
                ["bash", str(ROOT / "install.sh"), "--replace-launcher"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(main_desktop.is_file())
            self.assertFalse(sep_desktop.exists())

            # 4. --uninstall removes Atom's launcher and plugin symlink.
            res = subprocess.run(["bash", str(ROOT / "install.sh"), "--uninstall"], env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(main_desktop.exists())
            self.assertFalse((plugins / "atom").exists())

            # 5. Foreign antigravity.desktop is never overwritten; default falls back to antigravity-atom.desktop.
            main_desktop.write_text("[Desktop Entry]\nName=Antigravity\nExec=/opt/Antigravity/antigravity %U\n", encoding="utf-8")
            res = subprocess.run(["bash", str(ROOT / "install.sh")], env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("Exec=/opt/Antigravity/antigravity %U", main_desktop.read_text(encoding="utf-8"))
            self.assertTrue(sep_desktop.is_file())
            self.assertIn("Name=Antigravity (Atom)\n", sep_desktop.read_text(encoding="utf-8"))
            res = subprocess.run(["bash", str(ROOT / "install.sh"), "--uninstall"], env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(main_desktop.is_file())
            self.assertFalse(sep_desktop.exists())
