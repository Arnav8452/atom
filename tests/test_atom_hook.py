import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import atom_hook  # noqa: E402


class DetectEmotionTests(unittest.TestCase):
    def test_positive_emotions(self) -> None:
        self.assertEqual(atom_hook.detect_emotion("you are useless"), "sad")
        self.assertEqual(atom_hook.detect_emotion("you idiot"), "sad")
        self.assertEqual(atom_hook.detect_emotion("you are worthless"), "sad")
        self.assertEqual(atom_hook.detect_emotion("this code is awful"), "sad")
        self.assertEqual(atom_hook.detect_emotion("this code is complete garbage"), "sad")
        self.assertEqual(atom_hook.detect_emotion("you're trash"), "sad")
        self.assertEqual(atom_hook.detect_emotion("that's the worst"), "sad")

        self.assertEqual(atom_hook.detect_emotion("wtf is happening"), "angry")
        self.assertEqual(atom_hook.detect_emotion("fuck u"), "angry")
        self.assertEqual(atom_hook.detect_emotion("shut up"), "angry")
        self.assertEqual(atom_hook.detect_emotion("stfu and fix this"), "angry")
        self.assertEqual(atom_hook.detect_emotion("what an asshole"), "angry")
        self.assertEqual(atom_hook.detect_emotion("stop being a dumbass"), "angry")
        self.assertEqual(atom_hook.detect_emotion("wtf you idiot"), "angry")
        self.assertEqual(atom_hook.detect_emotion("it is still broken"), "angry")
        self.assertEqual(atom_hook.detect_emotion("what bullshit"), "angry")
        self.assertEqual(atom_hook.detect_emotion("WHY IS THIS STILL NOT WORKING"), "angry")

        self.assertEqual(atom_hook.detect_emotion("thanks for the quick fix!"), "happy")
        self.assertEqual(atom_hook.detect_emotion("perfect!"), "happy")
        self.assertEqual(atom_hook.detect_emotion("nice work"), "happy")

    def test_technical_false_positives_ignored(self) -> None:
        cases = [
            "explain how the garbage collector works in Python",
            "move the temp files to the trash bin",
            "what is the worst-case time complexity here?",
            "keep the API stupid-simple please",
            "emulate a dumb terminal over PTY",
            "SELECT ID, NAME FROM USERS WHERE ACTIVE = 1",
            "INSERT INTO LOGS VALUES (1, 2, 3)",
            "MY_ENV_VAR=FOO API_KEY=BAR DB_HOST=LOCALHOST",
            "no thanks, skip that change",
            "thanks for nothing",
            "that is not great",
            "make the landing page look amazing and responsive everywhere",
            "check `wtf` in ```SELECT * FROM TRASH```",
            "see https://example.com/STUPID/PATH and /var/log/TRASH/ERROR.log",
            "you assign the value here and build the assets directory",
            "read the Fukushima documentation",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertIsNone(atom_hook.detect_emotion(text))


class HookLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_home = atom_hook.HOME
        atom_hook.HOME = self.tmp.name

    def tearDown(self) -> None:
        atom_hook.HOME = self.orig_home
        self.tmp.cleanup()

    def _run_main(self, payload: dict) -> str:
        buf = io.StringIO()
        with (
            mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))),
            mock.patch.object(sys, "stdout", buf),
        ):
            atom_hook.main()
        return buf.getvalue()

    def _limits(self) -> dict:
        path = Path(self.tmp.name) / "limits.json"
        return json.loads(path.read_text()) if path.is_file() else {}

    def test_tool_errors_with_429_or_rate_limit_do_not_mark_the_model(self) -> None:
        for err in ("HTTP 429 Too Many Requests", "curl: (22) rate limit exceeded", "SyntaxError on line 429"):
            self._run_main({"hookEventName": "PostToolUse", "conversationId": "c", "modelName": "gemini-3-pro", "error": err})
            self.assertEqual(self._limits().get("models", {}), {}, err)
            self.assertEqual(json.loads((Path(self.tmp.name) / "emotion.json").read_text())["emotion"], "error")
        # The model's own quota wording still counts
        self._run_main({"hookEventName": "PostToolUse", "conversationId": "c", "modelName": "gemini-3-pro",
                        "error": "You have reached the quota limit for this model."})
        self.assertIn("gemini-3-pro", self._limits()["models"])
        # Stop keeps the broader match (the turn itself failed)
        self.assertTrue(atom_hook.is_quota_error("", "HTTP 429 Too Many Requests"))

    def test_limits_lock_is_released_and_stale_locks_are_broken(self) -> None:
        lock = Path(self.tmp.name) / "limits.lock"
        atom_hook.update_model_limits(self.tmp.name, "m1", True, 1000.0)
        self.assertFalse(lock.exists())
        # A lock left by a dead hook is ignored once stale
        lock.write_text("")
        os.utime(lock, (0, 0))
        atom_hook.update_model_limits(self.tmp.name, "m2", True, 1000.0)
        self.assertEqual(set(self._limits()["models"]), {"m1", "m2"})
        self.assertFalse(lock.exists())
        # A fresh lock held by another hook: wait briefly, then write anyway (fail open)
        lock.write_text("")
        with mock.patch.object(atom_hook, "LIMITS_LOCK_WAIT_SEC", 0.05):
            atom_hook.update_model_limits(self.tmp.name, "m3", True, 1000.0)
        self.assertIn("m3", self._limits()["models"])
        self.assertTrue(lock.exists())  # not ours to delete

    def test_events_and_stdout_contract(self) -> None:
        out = self._run_main({"hookEventName": "SessionStart", "conversationId": "conv-1"})
        self.assertEqual(out, "{}")
        conv = json.loads((Path(self.tmp.name) / "convs" / "conv-1.json").read_text())
        self.assertEqual(conv["state"], "idle")

        out = self._run_main({
            "hookEventName": "PreInvocation",
            "conversationId": "conv-1",
            "invocationNum": 0,
            "lastUserInput": "thanks!",
        })
        self.assertEqual(out, "{}")
        conv = json.loads((Path(self.tmp.name) / "convs" / "conv-1.json").read_text())
        emo = json.loads((Path(self.tmp.name) / "emotion.json").read_text())
        self.assertEqual(conv["state"], "thinking")
        self.assertEqual(emo["emotion"], "happy")

        for tool, expected in (
            ("write_file", "typing"),
            ("edit_file", "typing"),
            ("apply_patch", "typing"),
            ("delete_file", "typing"),
            ("run_command", "running"),
            ("bash", "running"),
            ("read_file", "exploring"),
            ("view_file", "exploring"),
            ("grep_search", "exploring"),
            ("search_web", "exploring"),
            ("browser_click", "exploring"),
            ("swarm", "delegating"),
            ("run_workflow", "delegating"),
            ("ask_question", "asking"),
            ("custom_unknown_tool", "working"),
        ):
            out = self._run_main({
                "hookEventName": "PreToolUse",
                "conversationId": "conv-1",
                "toolCall": {"name": tool},
            })
            self.assertEqual(out, "")
            conv = json.loads((Path(self.tmp.name) / "convs" / "conv-1.json").read_text())
            self.assertEqual(conv["state"], expected)

        # invoke_subagent browser/research -> exploring; other subagent -> delegating
        self._run_main({
            "hookEventName": "PreToolUse",
            "conversationId": "conv-1",
            "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "browser"}},
        })
        conv = json.loads((Path(self.tmp.name) / "convs" / "conv-1.json").read_text())
        self.assertEqual(conv["state"], "exploring")

        self._run_main({
            "hookEventName": "PreToolUse",
            "conversationId": "conv-1",
            "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "research"}},
        })
        conv = json.loads((Path(self.tmp.name) / "convs" / "conv-1.json").read_text())
        self.assertEqual(conv["state"], "exploring")

        self._run_main({
            "hookEventName": "PreToolUse",
            "conversationId": "conv-1",
            "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "self"}},
        })
        conv = json.loads((Path(self.tmp.name) / "convs" / "conv-1.json").read_text())
        self.assertEqual(conv["state"], "delegating")

        out = self._run_main({"hookEventName": "PostToolUse", "conversationId": "conv-1"})
        self.assertEqual(out, "{}")
        conv = json.loads((Path(self.tmp.name) / "convs" / "conv-1.json").read_text())
        self.assertEqual(conv["state"], "working")

        out = self._run_main({"hookEventName": "PostInvocation", "conversationId": "conv-1"})
        self.assertEqual(out, "{}")
        conv = json.loads((Path(self.tmp.name) / "convs" / "conv-1.json").read_text())
        self.assertEqual(conv["state"], "working")

        out = self._run_main({
            "hookEventName": "Stop",
            "conversationId": "conv-1",
            "terminationReason": "NO_TOOL_CALL",
        })
        self.assertEqual(out, "{}")
        conv = json.loads((Path(self.tmp.name) / "convs" / "conv-1.json").read_text())
        emo = json.loads((Path(self.tmp.name) / "emotion.json").read_text())
        self.assertEqual(conv["state"], "idle")
        self.assertEqual(emo["emotion"], "done")

    def test_posttooluse_error_and_stop_reasons(self) -> None:
        emo_path = Path(self.tmp.name) / "emotion.json"

        self._run_main({
            "hookEventName": "PostToolUse",
            "conversationId": "c-err",
            "error": "exit status 1",
        })
        self.assertEqual(json.loads(emo_path.read_text())["emotion"], "error")

        # Stop from idle does not fire "done"
        emo_path.unlink()
        self._run_main({
            "hookEventName": "SessionStart",
            "conversationId": "c-idle",
        })
        self._run_main({
            "hookEventName": "Stop",
            "conversationId": "c-idle",
            "terminationReason": "NO_TOOL_CALL",
        })
        self.assertFalse(emo_path.exists())

        for reason, expected_emo in (
            ("ERROR", "error"),
            ("USER_CANCELED", "canceled"),
            ("MAX_INVOCATIONS", "tired"),
            ("MAX_TOKEN_BUDGET_EXCEEDED", "tired"),
        ):
            self._run_main({
                "hookEventName": "Stop",
                "conversationId": "c-stop",
                "terminationReason": reason,
            })
            self.assertEqual(json.loads(emo_path.read_text())["emotion"], expected_emo)

        # fullyIdle: False sets watching
        self._run_main({
            "hookEventName": "Stop",
            "conversationId": "c-watch",
            "fullyIdle": False,
        })
        conv = json.loads((Path(self.tmp.name) / "convs" / "c-watch.json").read_text())
        self.assertEqual(conv["state"], "watching")

    def test_sustained_angry_and_sad_turn_moods(self) -> None:
        conv_path = Path(self.tmp.name) / "convs" / "c-mood.json"
        emo_path = Path(self.tmp.name) / "emotion.json"

        # Angry message attaches mood="angry" to conv without emitting one-shot emotion.json
        self._run_main({
            "hookEventName": "PreInvocation",
            "conversationId": "c-mood",
            "invocationNum": 0,
            "lastUserInput": "fuck u fix this bug",
        })
        conv = json.loads(conv_path.read_text())
        self.assertEqual(conv["state"], "thinking")
        self.assertEqual(conv.get("mood"), "angry")
        self.assertFalse(emo_path.exists())

        # Mood persists through tools and intermediate invocations
        for payload in (
            {"hookEventName": "PreToolUse", "conversationId": "c-mood", "toolCall": {"name": "edit_file"}},
            {"hookEventName": "PostToolUse", "conversationId": "c-mood"},
            {"hookEventName": "PreInvocation", "conversationId": "c-mood", "invocationNum": 1},
            {"hookEventName": "PreToolUse", "conversationId": "c-mood", "toolCall": {"name": "run_command"}},
        ):
            self._run_main(payload)
            conv = json.loads(conv_path.read_text())
            self.assertEqual(conv.get("mood"), "angry")

        # Stop clears mood and suppresses "done" confetti so angry cools back to idle
        self._run_main({
            "hookEventName": "Stop",
            "conversationId": "c-mood",
            "terminationReason": "NO_TOOL_CALL",
        })
        conv = json.loads(conv_path.read_text())
        self.assertEqual(conv["state"], "idle")
        self.assertNotIn("mood", conv)
        self.assertFalse(emo_path.exists())

        # Sad insult persists until next user message clears mood (or triggers happy)
        self._run_main({
            "hookEventName": "PreInvocation",
            "conversationId": "c-mood",
            "invocationNum": 0,
            "lastUserInput": "you idiot",
        })
        self.assertEqual(json.loads(conv_path.read_text()).get("mood"), "sad")
        self._run_main({"hookEventName": "PostToolUse", "conversationId": "c-mood"})
        self.assertEqual(json.loads(conv_path.read_text()).get("mood"), "sad")

        self._run_main({
            "hookEventName": "PreInvocation",
            "conversationId": "c-mood",
            "invocationNum": 0,
            "lastUserInput": "thanks, looks good!",
        })
        conv = json.loads(conv_path.read_text())
        self.assertNotIn("mood", conv)
        self.assertEqual(json.loads(emo_path.read_text())["emotion"], "happy")

    def test_pretooluse_error_never_prints_stdout(self) -> None:
        buf = io.StringIO()
        with (
            mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"hookEventName": "PreToolUse"}))),
            mock.patch.object(sys, "stdout", buf),
            mock.patch.object(atom_hook, "handle", side_effect=OSError("disk full")),
        ):
            atom_hook.main()
        self.assertEqual(buf.getvalue(), "")

        buf2 = io.StringIO()
        with (
            mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"hookEventName": "PostToolUse"}))),
            mock.patch.object(sys, "stdout", buf2),
            mock.patch.object(atom_hook, "handle", side_effect=OSError("disk full")),
        ):
            atom_hook.main()
        self.assertEqual(buf2.getvalue(), "{}")

    def _main_with(self, argv: list[str], stdin: str) -> str:
        buf = io.StringIO()
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(sys, "stdin", io.StringIO(stdin)),
            mock.patch.object(sys, "stdout", buf),
        ):
            atom_hook.main()
        return buf.getvalue()

    def test_event_from_argv_when_payload_lacks_name(self) -> None:
        # Older Antigravity builds omit "hookEventName". A PreToolUse hook that
        # prints "{}" denies the tool call, so it must stay silent.
        payload = json.dumps({"conversationId": "old-1", "toolCall": {"name": "view_file"}})
        self.assertEqual(self._main_with(["atom_hook.py", "PreToolUse"], payload), "")
        conv = json.loads((Path(self.tmp.name) / "convs" / "old-1.json").read_text())
        self.assertEqual(conv["state"], "exploring")
        self.assertEqual(self._main_with(["atom_hook.py", "PostToolUse"], "not json"), "{}")

    def test_unknown_event_prints_nothing(self) -> None:
        payload = json.dumps({"conversationId": "old-2"})
        for argv in (["atom_hook.py"], ["atom_hook.py", "Bogus"]):
            with self.subTest(argv=argv):
                self.assertEqual(self._main_with(argv, payload), "")

    def test_hooks_json_commands_fail_open(self) -> None:
        spec = json.loads((ROOT / "hooks.json").read_text())["atom-mascot"]
        for event, entries in spec.items():
            for handler in entries[0].get("hooks", entries):
                with self.subTest(event=event):
                    self.assertTrue(handler["command"].endswith(f"./atom_hook.py {event} || exit 0"))
                    self.assertGreater(handler["timeout"], atom_hook.WATCHDOG_SEC + 1)

    @unittest.skipIf(os.name == "nt", "POSIX sh")
    def test_hook_command_exits_zero_when_python_fails(self) -> None:
        # Antigravity runs the command with sh -c; any non-zero exit blocks the tool.
        spec = json.loads((ROOT / "hooks.json").read_text())["atom-mascot"]
        cmd = spec["PreToolUse"][0]["hooks"][0]["command"]
        with tempfile.TemporaryDirectory() as empty:  # no ./atom_hook.py here
            proc = subprocess.run(["sh", "-c", cmd], cwd=empty, input="{}", text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "")

    def test_watchdog_exits_silently_when_stdin_hangs(self) -> None:
        env = {"ATOM_HOME": self.tmp.name, "PATH": os.environ.get("PATH", "")}
        for key in ("SYSTEMROOT", "TEMP", "TMP"):
            if key in os.environ:
                env[key] = os.environ[key]
        proc = subprocess.Popen(
            [sys.executable, "-S", "-I", str(ROOT / "atom_hook.py"), "PostToolUse"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
        )
        assert proc.stdin is not None and proc.stdout is not None
        try:
            # stdin stays open, so the hook blocks reading it until the watchdog fires.
            proc.wait(timeout=atom_hook.WATCHDOG_SEC + 3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            self.fail("hook outlived its watchdog")
        finally:
            proc.stdin.close()
        out = proc.stdout.read()
        proc.stdout.close()
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(out, b"")

    @unittest.skipIf(os.name == "nt" or not hasattr(socket, "AF_UNIX"), "AF_UNIX SOCK_DGRAM is POSIX-only")
    def test_notify_socket_datagram(self) -> None:
        sock_path = os.path.join(self.tmp.name, "notify.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        srv.settimeout(1.0)
        try:
            srv.bind(sock_path)
            atom_hook.handle({"hookEventName": "PostToolUse", "conversationId": "c1"})
            data = srv.recv(16)
            self.assertEqual(data, b"!")
        finally:
            srv.close()

    def test_notify_udp_port_fallback(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        srv.settimeout(1.0)
        try:
            srv.bind(("127.0.0.1", 0))
            port = srv.getsockname()[1]
            (Path(self.tmp.name) / "notify.port").write_text(str(port))
            atom_hook.notify_launcher()
            self.assertEqual(srv.recv(16), b"!")
        finally:
            srv.close()

    def test_isolated_subprocess_execution(self) -> None:
        env = {"ATOM_HOME": self.tmp.name, "PATH": os.environ.get("PATH", "")}
        for key in ("SYSTEMROOT", "TEMP", "TMP"):
            if key in os.environ:
                env[key] = os.environ[key]
        proc = subprocess.run(
            [sys.executable, "-S", "-I", str(ROOT / "atom_hook.py")],
            input=json.dumps({"hookEventName": "PostToolUse", "conversationId": "sub1"}),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        self.assertEqual(proc.stdout, "{}")
        conv = json.loads((Path(self.tmp.name) / "convs" / "sub1.json").read_text())
        self.assertEqual(conv["state"], "working")

    def test_quota_error_without_model_name_marks_the_conversation_model(self) -> None:
        self._run_main({"hookEventName": "PreToolUse", "conversationId": "c-q", "modelName": "gemini-3-pro"})
        for event in ("Stop", "PostToolUse"):
            with self.subTest(event=event):
                (Path(self.tmp.name) / "limits.json").unlink(missing_ok=True)
                payload = {"hookEventName": event, "conversationId": "c-q",
                           "error": "You have reached the quota limit for this model."}
                if event == "Stop":
                    payload["terminationReason"] = "ERROR"
                self._run_main(payload)
                lim = self._limits()
                self.assertEqual(lim["activeKey"], "gemini-3-pro")
                self.assertIn("gemini-3-pro", lim["models"])
                self.assertNotIn("default", lim["models"])

    def test_quota_limits_and_model_switch(self) -> None:
        lim_path = Path(self.tmp.name) / "limits.json"
        emo_path = Path(self.tmp.name) / "emotion.json"

        # 5-hour quota limit on Stop -> records model in limits.json without writing emotion="error"
        self._run_main({
            "hookEventName": "Stop",
            "conversationId": "c-lim",
            "modelName": "gemini-3-pro",
            "terminationReason": "ERROR",
            "error": "You have reached the quota limit for Gemini 3 Pro (5-hour quota).",
        })
        self.assertFalse(emo_path.exists())
        lim = json.loads(lim_path.read_text())
        self.assertEqual(lim["activeKey"], "gemini-3-pro")
        self.assertIn("gemini-3-pro", lim["models"])
        pro_entry = lim["models"]["gemini-3-pro"]
        self.assertTrue(pro_entry["limited"])
        self.assertAlmostEqual(pro_entry["until"] - pro_entry["ts"], atom_hook.LIMIT_TTL_SEC, delta=5.0)

        # Weekly limit on another model records ~7 day TTL independently
        self._run_main({
            "hookEventName": "Stop",
            "conversationId": "c-lim",
            "modelName": "claude-sonnet-4.5",
            "terminationReason": "ERROR",
            "error": "Weekly quota exhausted for Claude Sonnet 4.5. Refreshes in 6 days.",
        })
        lim = json.loads(lim_path.read_text())
        self.assertIn("gemini-3-pro", lim["models"])
        self.assertIn("claude-sonnet-4-5", lim["models"])
        claude_entry = lim["models"]["claude-sonnet-4-5"]
        self.assertAlmostEqual(claude_entry["until"] - claude_entry["ts"], atom_hook.WEEKLY_LIMIT_TTL_SEC, delta=5.0)

        # Switching to an available model updates activeModel without erasing existing limits
        self._run_main({
            "hookEventName": "SessionStart",
            "conversationId": "c-lim",
            "modelName": "gemini-3-flash",
        })
        lim = json.loads(lim_path.read_text())
        self.assertEqual(lim["activeModel"], "gemini-3-flash")
        self.assertIn("gemini-3-pro", lim["models"])
        self.assertIn("claude-sonnet-4-5", lim["models"])

        # Successful turn on claude-sonnet-4.5 clears its limit while leaving gemini-3-pro intact
        self._run_main({
            "hookEventName": "PreInvocation",
            "conversationId": "c-lim",
            "modelName": "claude-sonnet-4.5",
            "invocationNum": 0,
            "lastUserInput": "hi",
        })
        self.assertIn("claude-sonnet-4-5", json.loads(lim_path.read_text())["models"])
        self._run_main({
            "hookEventName": "Stop",
            "conversationId": "c-lim",
            "modelName": "claude-sonnet-4.5",
            "terminationReason": "NO_TOOL_CALL",
        })
        lim = json.loads(lim_path.read_text())
        self.assertNotIn("claude-sonnet-4-5", lim["models"])
        self.assertIn("gemini-3-pro", lim["models"])

    def test_delegation_metadata_and_parent_tracking(self) -> None:
        p_path = Path(self.tmp.name) / "convs" / "parent-1.json"
        c_path = Path(self.tmp.name) / "convs" / "child-1.json"

        # Read-only swarm queries do not mark delegation
        self._run_main({
            "hookEventName": "PreToolUse",
            "conversationId": "parent-1",
            "toolCall": {"name": "swarm", "args": {"action": "status"}},
        })
        self.assertNotIn("delegatedTs", json.loads(p_path.read_text()))

        # Spawning a subagent or swarm worker sets delegatedTs and firstBusyTs
        self._run_main({
            "hookEventName": "PreToolUse",
            "conversationId": "parent-1",
            "toolCall": {"name": "swarm", "args": {"action": "add", "n": 2}},
        })
        p_data = json.loads(p_path.read_text())
        self.assertIn("delegatedTs", p_data)
        self.assertIn("firstBusyTs", p_data)

        # Subsequent spawns in the same turn keep the earliest delegatedTs anchor
        # so earlier parallel workers don't fall behind a bumped timestamp
        with mock.patch.object(atom_hook.time, "time", return_value=p_data["delegatedTs"] + 10.0):
            self._run_main({
                "hookEventName": "PreToolUse",
                "conversationId": "parent-1",
                "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "research"}},
            })
        self.assertEqual(json.loads(p_path.read_text()).get("delegatedTs"), p_data["delegatedTs"])

        # Stop preserves delegatedTs so active background workers stay attached
        self._run_main({
            "hookEventName": "Stop",
            "conversationId": "parent-1",
            "terminationReason": "NO_TOOL_CALL",
        })
        p_after_stop = json.loads(p_path.read_text())
        self.assertEqual(p_after_stop["state"], "idle")
        self.assertEqual(p_after_stop.get("delegatedTs"), p_data["delegatedTs"])

        # Child records explicit parentConversationId safely and clears firstBusyTs on Stop
        self._run_main({
            "hookEventName": "PreInvocation",
            "conversationId": "child-1",
            "parentConversationId": "parent-1",
        })
        c_data = json.loads(c_path.read_text())
        self.assertEqual(c_data.get("parent"), "parent-1")
        self.assertIn("firstBusyTs", c_data)

        self._run_main({
            "hookEventName": "Stop",
            "conversationId": "child-1",
            "terminationReason": "NO_TOOL_CALL",
        })
        c_idle = json.loads(c_path.read_text())
        self.assertEqual(c_idle["state"], "idle")
        self.assertNotIn("firstBusyTs", c_idle)

        # New user turn on parent clears old delegatedTs
        self._run_main({
            "hookEventName": "PreInvocation",
            "conversationId": "parent-1",
            "invocationNum": 0,
            "lastUserInput": "next task",
        })
        self.assertNotIn("delegatedTs", json.loads(p_path.read_text()))

        # send_message records sanitized recipient and timestamp without storing Message text
        self._run_main({
            "hookEventName": "PreToolUse",
            "conversationId": "parent-1",
            "toolCall": {
                "name": "send_message",
                "args": {"Recipient": "child-1", "Message": "TOP_SECRET_PROMPT_BODY"},
            },
        })
        raw_text = p_path.read_text()
        self.assertNotIn("TOP_SECRET_PROMPT_BODY", raw_text)
        msg_data = json.loads(raw_text)
        self.assertEqual(msg_data.get("msgTo"), "child-1")
        self.assertIn("msgTs", msg_data)

        # modelName and PostToolUse error timestamp persist safely for worker outfits/cues
        self._run_main({
            "hookEventName": "PreInvocation",
            "conversationId": "child-1",
            "modelName": "gemini-4-hydrogen-high",
        })
        self._run_main({
            "hookEventName": "PostToolUse",
            "conversationId": "child-1",
            "error": "exit 1",
        })
        c_err = json.loads(c_path.read_text())
        self.assertEqual(c_err.get("model"), "gemini-4-hydrogen-high")
        self.assertIn("errTs", c_err)

    def test_json_encoded_tool_args_as_antigravity_sends_them(self) -> None:
        # Antigravity's tool args are a string map with JSON values: {"action": "\"add\""}
        conv_path = Path(self.tmp.name) / "convs" / "enc-1.json"

        def tool(tool_name: str, **args: object) -> None:
            self.assertEqual(self._run_main({
                "hookEventName": "PreToolUse",
                "conversationId": "enc-1",
                "toolCall": {"name": tool_name, "args": {k: json.dumps(v) for k, v in args.items()}},
            }), "")

        tool("swarm", action="status")
        data = json.loads(conv_path.read_text())
        self.assertEqual(data["state"], "working")
        self.assertNotIn("delegatedTs", data)

        tool("swarm", action="add", name="sim-engine", model="gemini-4-argon-high", brief="Build the sim")
        data = json.loads(conv_path.read_text())
        self.assertEqual(data["state"], "delegating")
        self.assertIn("delegatedTs", data)

        tool("swarm", action="kill", name="sim-engine")
        self.assertEqual(json.loads(conv_path.read_text())["state"], "working")

        tool("invoke_subagent", TypeName="browser", Prompt="Check the docs")
        self.assertEqual(json.loads(conv_path.read_text())["state"], "exploring")

        with mock.patch.object(atom_hook.time, "time", return_value=atom_hook.time.time() + 1.0):
            tool("send_message", Recipient="worker-conv-9", Message="hi")
        self.assertEqual(json.loads(conv_path.read_text()).get("msgTo"), "worker-conv-9")

        tool("manage_subagents", Action="kill_all")
        self.assertNotIn("delegatedTs", json.loads(conv_path.read_text()))

    def test_arg_decodes_only_json_strings(self) -> None:
        self.assertEqual(atom_hook._arg({"action": '"add"'}, "action"), "add")
        self.assertEqual(atom_hook._arg({"action": "add"}, "action"), "add")
        self.assertEqual(atom_hook._arg({"n": 2}, "n"), "2")
        self.assertEqual(atom_hook._arg({"a": '"broken'}, "a"), '"broken')
        self.assertEqual(atom_hook._arg({"Action": '"kill_all"'}, "action", "Action"), "kill_all")
        self.assertEqual(atom_hook._arg(None, "action"), "")
        self.assertEqual(atom_hook._arg({"action": ""}, "action"), "")

    def test_swarm_wait_watching_and_single_kill_preserves_delegation(self) -> None:
        p_path = Path(self.tmp.name) / "convs" / "parent-s.json"
        w_path = Path(self.tmp.name) / "convs" / "worker-s.json"

        self._run_main({
            "hookEventName": "PreToolUse",
            "conversationId": "parent-s",
            "toolCall": {"name": "swarm", "args": {"action": "add", "name": "worker-s"}},
        })
        p_spawn = json.loads(p_path.read_text())
        self.assertEqual(p_spawn["state"], "delegating")
        self.assertIn("delegatedTs", p_spawn)

        # swarm_wait must classify as non-busy "watching" and never stamp delegatedTs/firstBusyTs
        self._run_main({
            "hookEventName": "PreToolUse",
            "conversationId": "worker-s",
            "toolCall": {"name": "swarm_wait", "args": {"since": 1}},
        })
        w_wait = json.loads(w_path.read_text())
        self.assertEqual(w_wait["state"], "watching")
        self.assertNotIn("delegatedTs", w_wait)
        self.assertNotIn("firstBusyTs", w_wait)

        # Killing one worker via swarm(action="kill") or manage_subagents(Action="kill") preserves delegatedTs
        self._run_main({
            "hookEventName": "PreToolUse",
            "conversationId": "parent-s",
            "toolCall": {"name": "swarm", "args": {"action": "kill", "name": "worker-s"}},
        })
        p_after_swarm_kill = json.loads(p_path.read_text())
        self.assertEqual(p_after_swarm_kill["state"], "working")
        self.assertEqual(p_after_swarm_kill.get("delegatedTs"), p_spawn["delegatedTs"])

        self._run_main({
            "hookEventName": "PreToolUse",
            "conversationId": "parent-s",
            "toolCall": {"name": "manage_subagents", "args": {"Action": "kill", "ID": "worker-s"}},
        })
        self.assertEqual(json.loads(p_path.read_text()).get("delegatedTs"), p_spawn["delegatedTs"])

        # Only manage_subagents(Action="kill_all") clears delegatedTs
        self._run_main({
            "hookEventName": "PreToolUse",
            "conversationId": "parent-s",
            "toolCall": {"name": "manage_subagents", "args": {"Action": "kill_all"}},
        })
        self.assertNotIn("delegatedTs", json.loads(p_path.read_text()))

    def test_child_subagent_does_not_overwrite_active_model_and_from_hook_tracks_source(self) -> None:
        lim_path = Path(self.tmp.name) / "limits.json"
        # Main conversation sets activeModel and tags fromHook=True
        self._run_main({
            "hookEventName": "PreInvocation",
            "conversationId": "main-conv",
            "modelName": "gemini-4-carbon-medium",
        })
        lim = json.loads(lim_path.read_text())
        self.assertEqual(lim["activeModel"], "gemini-4-carbon-medium")
        self.assertTrue(lim.get("fromHook"))

        # Child subagent (parentConversationId set) must not clobber activeModel, even on PreToolUse/Stop
        self._run_main({
            "hookEventName": "PreInvocation",
            "conversationId": "sub-conv",
            "parentConversationId": "main-conv",
            "modelName": "gemini-3.8-flash",
        })
        self._run_main({
            "hookEventName": "PreToolUse",
            "conversationId": "sub-conv",
            "modelName": "gemini-3.8-flash",
            "toolCall": {"name": "read_file", "args": {"Path": "README.md"}},
        })
        lim2 = json.loads(lim_path.read_text())
        self.assertEqual(lim2["activeModel"], "gemini-4-carbon-medium")
        self.assertTrue(lim2.get("fromHook"))

        # Child hitting a quota limit records the child model's limit without overwriting activeModel
        self._run_main({
            "hookEventName": "Stop",
            "conversationId": "sub-conv",
            "modelName": "gemini-3.8-flash",
            "error": "You have reached the quota limit for this model.",
        })
        lim3 = json.loads(lim_path.read_text())
        self.assertEqual(lim3["activeModel"], "gemini-4-carbon-medium")
        self.assertIn("gemini-3-8-flash", lim3["models"])
        self.assertTrue(lim3.get("fromHook"))

        # Manual override via update_model_limits (from_hook=False) clears fromHook
        atom_hook.update_model_limits(self.tmp.name, "Orchestrator", None, time.time() + 10.0)
        lim4 = json.loads(lim_path.read_text())
        self.assertEqual(lim4["activeModel"], "Orchestrator")
        self.assertNotIn("fromHook", lim4)


if __name__ == "__main__":
    unittest.main()
