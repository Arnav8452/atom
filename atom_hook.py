#!/usr/bin/env python3
"""Antigravity hook -> Atom mascot state (read by atom_launch.py).

Antigravity runs this (via hooks.json) for every lifecycle event, with the
event payload as JSON on stdin. Hooks block the agent loop, so this stays
stdlib-only (-S -I safe), does tiny atomic file writes plus an optional datagram
wakeup, and always exits 0.

Antigravity blocks the tool call when a PreToolUse hook fails, prints any
JSON (even "{}" means deny) or times out. So this hook fails open: hooks.json
ends each command with "|| exit 0" (in case Python can't start) and a watchdog
exits 0 with no output well before Antigravity's timeout.

Event -> state (order verified against Antigravity):
  SessionStart              idle
  PreInvocation             thinking  (the first one of a turn also reads
                                       the user's prompt for a reaction)
  PreToolUse                typing    for tools that edit or write files,
                            thinking  for everything else (reading, search,
                                      commands, browsing)
  PostToolUse               thinking
  Stop                      idle

State lives in ~/.antigravity-atom (override with ATOM_HOME):
  convs/<conversationId>.json  {"state", "ts"}  one file per conversation, so
                                                parallel agents don't clobber
                                                each other
  emotion.json                 {"emotion", "ts"}           latest reaction
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import time

HOME = os.environ.get("ATOM_HOME") or os.path.join(os.path.expanduser("~"), ".antigravity-atom")

EVENT_STATE = {
    "SessionStart": "idle",
    "PreInvocation": "thinking",
    "PreToolUse": "typing",
    "PostToolUse": "working",
    "PostInvocation": "working",
    "Stop": "idle",
}

BUSY_STATES = frozenset({"thinking", "typing", "working", "exploring", "running", "delegating", "asking"})
# hooks.json gives each command 5 s. Leave quietly well before that.
WATCHDOG_SEC = 2.0
LIMIT_TTL_SEC = 5 * 3600
WEEKLY_LIMIT_TTL_SEC = 7 * 24 * 3600
QUOTA_ERROR_RE = re.compile(
    r"(?:"
    r"you\s+have\s+reached\s+the\s+quota\s+limit|"
    r"quota\b.*\b(?:exhaust\w*|exceed\w*|reach\w*|limit\w*)|"
    r"(?:exhaust\w*|exceed\w*|reach\w*)\s+(?:\w+\s+){0,4}quota|"
    r"rate\s*limit(?:ed)?|usage\s+limit|"
    r"plan(?:'s)?\s+(?:baseline\s+)?quota|"
    r"(?:5[-\s]?hour|weekly)\s+(?:quota|limit)|"
    r"resume\s+using\s+this\s+model\s+at|"
    r"too\s+many\s+requests|resource[_\s-]?exhausted|\b429\b"
    r")",
    re.IGNORECASE,
)
# A tool's own output (an HTTP 429 from curl, "rate limit" in a test log) is
# not the model's quota. PostToolUse errors only count with wording the agent
# uses for the model itself.
MODEL_QUOTA_ERROR_RE = re.compile(
    r"(?:"
    r"you\s+have\s+reached\s+the\s+quota\s+limit|"
    r"resume\s+using\s+this\s+model\s+at|"
    r"plan(?:'s)?\s+(?:baseline\s+)?quota|"
    r"model\b.{0,40}\b(?:quota|rate\s*limit|usage\s+limit)|"
    r"(?:5[-\s]?hour|weekly)\s+(?:quota|limit)"
    r")",
    re.IGNORECASE,
)
QUOTA_TERM_RE = re.compile(r"QUOTA|RATE_LIMIT|RESOURCE_EXHAUSTED|USAGE_LIMIT", re.IGNORECASE)
WEEKLY_LIMIT_RE = re.compile(r"week(?:ly)?|baseline\s+quota|next\s+week|\b\d+\s+days?\b", re.IGNORECASE)

# Tool classification for PreToolUse.
EDIT_TOOL_RE = re.compile(
    r"write|edit|replace|create_file|delete_file|file_change|code_action|propose_code|apply_patch|apply_diff|patch_file",
    re.IGNORECASE,
)
RUN_TOOL_RE = re.compile(r"run_command|bash|shell|terminal|\bexec\b", re.IGNORECASE)
DELEGATE_TOOL_RE = re.compile(r"invoke_subagent|\bswarm\b|run_workflow", re.IGNORECASE)
MANAGE_SUBAGENTS_RE = re.compile(r"manage_subagents", re.IGNORECASE)
MESSAGE_TOOL_RE = re.compile(r"send_message", re.IGNORECASE)
SWARM_INFO_ACTIONS = frozenset({"status", "models", "title", "model"})
ASK_TOOL_RE = re.compile(r"ask_question", re.IGNORECASE)
EXPLORE_TOOL_RE = re.compile(r"read_file|view_file|grep|find|list_dir|search_web|browser_", re.IGNORECASE)

# Insults aimed at the agent (avoid common dev terms like "garbage collector" or "worst-case").
SAD_RE = re.compile(
    r"(?:"
    r"\b(stupid(?:er|est)?(?!-simple)|dumb(?:er|est)?(?!\s+terminal)|useless|worthless|hopeless|"
    r"incompetent|clueless|idiot(?:ic)?|moron(?:ic)?|imbecile|loser|clown|pathetic|"
    r"brain\s*dead|disappoint(?:ing|ed)|hate\s+(?:u|you)|bad\s+(?:ai|bot|agent)|"
    r"(?:u|you)\s+suck)\b"
    r"|"
    r"\b(?:you(?:'re|\s+are)|u(?:'re|\s+r)?|this\s+(?:is|code\s+is)|that(?:'s|\s+is))\s+"
    r"(?:so\s+|complete\s+|total\s+|pure\s+|utter\s+)?(?:trash|garbage|rubbish|the\s+worst|"
    r"horrible|terrible|awful)\b"
    r")",
    re.IGNORECASE,
)
# Profanity, abuse, hostility, and repeated frustration.
ANGRY_RE = re.compile(
    r"(?:"
    r"\b(wtf|wth|fu+ck+\w*|fck+\w*|fuk+(?:ing|er|ed|off)?|m(?:other)?f+u+c*k\w*|mofo\w*|"
    r"sh[i1]+t+\w*|bullsh[i1]+t+\w*|b[i1]tch\w*|bastard\w*|cunt\w*|"
    r"d[i1]ck(?:head|wad|face)\w*|d[i1]psh[i1]t\w*|dumbass\w*|jackass\w*|smartass\w*|"
    r"ass(?:hole|hat|wipe|clown)\w*|prick|wanker\w*|twat\w*|douche(?:bag)?\w*|"
    r"crap+(?:y)?|ffs|goddamn\w*|damn(?:\s+(?:it|u|you))?|bloody\s+hell|"
    r"for\s+(?:god'?s|fuck'?s|fuk'?s|chr[i1]st'?s)\s+sake|"
    r"(?:what|why)\s+the\s+(?:hell|heck|fu+ck+)|"
    r"shut\s+(?:the\s+(?:fu+ck+|fck|hell)\s+|your\s+mouth|it\s+)?up|stfu|gtfo|piss\s+off|"
    r"(?:screw|damn)\s+(?:u|you|this)|go\s+to\s+hell|drop\s+dead|get\s+lost|"
    r"piece\s+of\s+(?:sh[i1]+t+|crap|trash|garbage)|"
    r"are\s+you\s+(?:kidding(?:\s+me)?|serious|insane|crazy)|"
    r"still\s+(?:broken|not\s+working|failing)|broken\s+again|nothing\s+works|ugh+|argh+)\b"
    r"|"
    r"(?<!\w)(?:f[\*_]{1,3}c?k\w*|sh[\*_]{1,2}t\w*|a(?:\$\$|\*\*)[-\s]?hole\w*|b[\*_]tch\w*)(?!\w)"
    r")",
    re.IGNORECASE,
)
# Praise. Thanks-style phrases count anywhere (unless negated/sarcastic); bare
# adjectives only when the whole message is a short reaction ("perfect!"),
# because "make the landing page look amazing" is a task, not a compliment.
THANKS_RE = re.compile(
    r"\b(thanks|thank\s+you|thx|great\s+(job|work)|nice\s+(job|work|one)|"
    r"good\s+(job|bot)|well\s+done|love\s+(it|this|you)|you\s+rock)\b",
    re.IGNORECASE,
)
PRAISE_RE = re.compile(r"\b(awesome|amazing|perfect|brilliant|excellent|nice|great|beautiful)\b", re.IGNORECASE)
NEG_PRAISE_RE = re.compile(
    r"\b(no\s+thanks|thanks\s+for\s+nothing|not\s+(?:great|nice|good|awesome|amazing|perfect|helpful))\b",
    re.IGNORECASE,
)
PRAISE_MAX_WORDS = 4

CODE_RE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
PATH_RE = re.compile(r"(?:^|\s)(?:~?/|(?:\./|\.\./))[A-Za-z0-9._/@-]+")
SQL_VERBS = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP", "WITH"})
NON_SHOUT_TOKEN_RE = re.compile(r"[_=/\\<>\{\}\[\]\d]|::")


def _is_shouting(text: str) -> bool:
    tokens = text.split()
    if not tokens:
        return False
    first = tokens[0].strip("().,;:!?\"'").upper()
    if first in SQL_VERBS:
        return False
    alpha_words = [
        tok for tok in tokens
        if not NON_SHOUT_TOKEN_RE.search(tok) and any(c.isalpha() for c in tok)
    ]
    if len(alpha_words) < 3:
        return False
    letters = [c for tok in alpha_words for c in tok if c.isalpha()]
    return len(letters) >= 12 and sum(c.isupper() for c in letters) / len(letters) > 0.8


def normalize_model_name(name: str) -> str:
    s = str(name or "").strip().lower()
    if "/" in s:
        s = s.rsplit("/", 1)[-1]
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def is_quota_error(term: str, error: object, tool: bool = False) -> bool:
    if QUOTA_TERM_RE.search(str(term or "")):
        return True
    err_text = str(error or "")
    return bool(err_text and (MODEL_QUOTA_ERROR_RE if tool else QUOTA_ERROR_RE).search(err_text))


LIMITS_LOCK_WAIT_SEC = 0.4   # well inside WATCHDOG_SEC; then write anyway (fail open)
LIMITS_LOCK_STALE_SEC = 5.0  # a lock this old belongs to a hook that died


def _acquire_limits_lock(home: str) -> str | None:
    """Best-effort cross-process lock for the limits.json read-modify-write."""
    path = os.path.join(home, "limits.lock")
    deadline = time.monotonic() + LIMITS_LOCK_WAIT_SEC
    while True:
        try:
            os.makedirs(home, mode=0o700, exist_ok=True)
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            return path
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(path) > LIMITS_LOCK_STALE_SEC:
                    os.unlink(path)
                    continue
            except OSError:
                pass
        except OSError:
            return None
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.01)


def update_model_limits(
    home: str,
    model: str,
    limited: bool | None,
    now: float,
    ttl: float = LIMIT_TTL_SEC,
    *,
    track_active: bool = True,
    from_hook: bool = False,
) -> dict:
    lock = _acquire_limits_lock(home)
    try:
        return _update_model_limits(home, model, limited, now, ttl, track_active=track_active, from_hook=from_hook)
    finally:
        if lock:
            try:
                os.unlink(lock)
            except OSError:
                pass


def _update_model_limits(
    home: str,
    model: str,
    limited: bool | None,
    now: float,
    ttl: float,
    *,
    track_active: bool = True,
    from_hook: bool = False,
) -> dict:
    limits_path = os.path.join(home, "limits.json")
    raw: dict = {}
    if os.path.isfile(limits_path):
        try:
            with open(limits_path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                raw = loaded
        except (OSError, ValueError):
            raw = {}
    models_in = raw.get("models")
    models: dict[str, dict] = {}
    if isinstance(models_in, dict):
        for k, v in models_in.items():
            if not isinstance(v, dict) or not v.get("limited"):
                continue
            try:
                until = float(v.get("until", 0))
            except (TypeError, ValueError):
                until = 0.0
            if until > now:
                models[k] = v

    clean_model = str(model or "").strip()
    key = normalize_model_name(clean_model)
    if key:
        if limited is True:
            models[key] = {
                "name": clean_model,
                "limited": True,
                "ts": now,
                "until": now + ttl,
            }
        elif limited is False:
            models.pop(key, None)

    update_active = track_active and bool(clean_model)
    if update_active:
        active_model = clean_model
        active_key = key
        next_from_hook = from_hook
    else:
        active_model = str(raw.get("activeModel") or "")
        active_key = str(raw.get("activeKey") or "")
        next_from_hook = bool(raw.get("fromHook"))

    data: dict[str, object] = {
        "models": models,
        "activeModel": active_model,
        "activeKey": active_key,
        "ts": now,
    }
    if next_from_hook:
        data["fromHook"] = True
    write_json(limits_path, data)
    return data


def detect_emotion(text: str) -> str | None:
    text = CODE_RE.sub(" ", text or "")
    text = URL_RE.sub(" ", text)
    text = PATH_RE.sub(" ", text).strip()
    if not text:
        return None
    if ANGRY_RE.search(text) or _is_shouting(text):
        return "angry"
    if SAD_RE.search(text):
        return "sad"
    if not NEG_PRAISE_RE.search(text) and (
        THANKS_RE.search(text) or (len(text.split()) <= PRAISE_MAX_WORDS and PRAISE_RE.search(text))
    ):
        return "happy"
    return None


def write_json(path: str, data: dict) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, mode=0o700, exist_ok=True)
    tmp = os.path.join(parent, f".{os.path.basename(path)}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data))
        # Windows refuses the replace while a reader has the file open; back
        # off (5 ms .. 40 ms, about 0.2 s in all) before giving up.
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(min(0.04, 0.005 * (attempt + 1)))
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def notify_launcher() -> None:
    if hasattr(socket, "AF_UNIX") and os.name != "nt":
        sock_path = os.path.join(HOME, "notify.sock")
        if os.path.exists(sock_path):
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            try:
                sock.setblocking(False)
                sock.sendto(b"!", sock_path)
                return
            except OSError:
                pass
            finally:
                sock.close()
    port_path = os.path.join(HOME, "notify.port")
    if os.path.isfile(port_path):
        try:
            with open(port_path, "r", encoding="utf-8") as fh:
                port = int(fh.read().strip())
            if 1 <= port <= 65535:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    sock.setblocking(False)
                    sock.sendto(b"!", ("127.0.0.1", port))
                finally:
                    sock.close()
        except (OSError, ValueError):
            pass


def _arg(args: object, *keys: str) -> str:
    """A tool argument as plain text.

    Antigravity sends tool arguments as a string map whose values are JSON
    (`{"action": "\"add\""}`), so a quoted JSON string is decoded; a plain
    value is used as is.
    """
    if not isinstance(args, dict):
        return ""
    for key in keys:
        value = args.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, str):
            text = value.strip()
            if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
                try:
                    decoded = json.loads(text)
                except ValueError:
                    decoded = None
                if isinstance(decoded, str):
                    return decoded
        return str(value)
    return ""


def _tool_action(args: object) -> str:
    return _arg(args, "action", "Action").strip().lower()


def _delegation_action(tool_call: dict) -> str | None:
    tool = str(tool_call.get("name") or "")
    args = tool_call.get("args")
    if DELEGATE_TOOL_RE.search(tool):
        if "swarm" in tool.lower():
            return "spawn" if _tool_action(args) in ("add", "spawn") else None
        return "spawn"
    if MANAGE_SUBAGENTS_RE.search(tool) and _tool_action(args) == "kill_all":
        return "kill_all"
    return None


def _sanitize_conv_id(value: object) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", raw)[:80]
    return cleaned or None


def classify_tool(tool_call: dict) -> str:
    tool = str(tool_call.get("name") or "")
    if re.search(r"\bswarm_wait\b", tool, re.IGNORECASE):
        return "watching"
    if EDIT_TOOL_RE.search(tool):
        return "typing"
    if RUN_TOOL_RE.search(tool):
        return "running"
    if DELEGATE_TOOL_RE.search(tool):
        args = tool_call.get("args") or {}
        if isinstance(args, dict):
            action = _tool_action(args)
            if "swarm" in tool.lower() and (action in SWARM_INFO_ACTIONS or action == "kill"):
                return "working"
            if _arg(args, "TypeName").strip().lower() in ("browser", "research"):
                return "exploring"
        return "delegating"
    if ASK_TOOL_RE.search(tool):
        return "asking"
    if EXPLORE_TOOL_RE.search(tool):
        return "exploring"
    return "working"


# --- main -------------------------------------------------------------------

def handle(payload: dict) -> None:
    event = payload.get("hookEventName", "")
    state = EVENT_STATE.get(event)
    if state is None:
        return
    now = time.time()
    conv = re.sub(r"[^A-Za-z0-9_-]", "", str(payload.get("conversationId") or "default"))[:80] or "default"
    conv_path = os.path.join(HOME, "convs", f"{conv}.json")
    emotion_path = os.path.join(HOME, "emotion.json")

    prev: dict = {}
    if os.path.isfile(conv_path):
        try:
            with open(conv_path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                prev = loaded
        except (OSError, ValueError):
            prev = {}

    prev_state = prev.get("state")
    prev_mood = prev.get("mood") if prev.get("mood") in ("angry", "sad") else None
    prev_delegated_ts = float(prev["delegatedTs"]) if isinstance(prev.get("delegatedTs"), (int, float)) else None
    prev_first_busy_ts = float(prev["firstBusyTs"]) if isinstance(prev.get("firstBusyTs"), (int, float)) else None
    prev_parent = _sanitize_conv_id(prev.get("parent"))
    prev_msg_to = _sanitize_conv_id(prev.get("msgTo"))
    prev_msg_ts = float(prev["msgTs"]) if isinstance(prev.get("msgTs"), (int, float)) else None
    prev_model = prev["model"].strip()[:80] if isinstance(prev.get("model"), str) and prev["model"].strip() else None
    prev_err_ts = float(prev["errTs"]) if isinstance(prev.get("errTs"), (int, float)) else None

    delegation_action = None
    msg_to = None
    msg_ts = None
    if event == "PreToolUse":
        tool_call = payload.get("toolCall")
        tc = tool_call if isinstance(tool_call, dict) else {}
        state = classify_tool(tc)
        delegation_action = _delegation_action(tc)
        if MESSAGE_TOOL_RE.search(str(tc.get("name") or "")):
            args = tc.get("args")
            if isinstance(args, dict):
                rec = _sanitize_conv_id(_arg(args, "Recipient", "recipient"))
                if rec and rec != conv:
                    msg_to = rec
                    msg_ts = now
    elif event == "Stop":
        state = "watching" if payload.get("fullyIdle") is False else "idle"

    if msg_ts is None and event not in ("SessionStart",) and not (event == "PreInvocation" and payload.get("invocationNum") == 0):
        if prev_msg_to and prev_msg_ts is not None and now - prev_msg_ts < 6.0:
            msg_to = prev_msg_to
            msg_ts = prev_msg_ts

    mood = None
    if event == "PreInvocation" and payload.get("invocationNum") == 0:
        # invocationNum 0 = first model call after a user message.
        # Angry/sad stay attached to this turn's conv state until Stop; happy stays a one-shot.
        emotion = detect_emotion(str(payload.get("lastUserInput") or ""))
        if emotion in ("angry", "sad"):
            mood = emotion
        elif emotion:
            write_json(emotion_path, {"emotion": emotion, "ts": now})
    elif event not in ("SessionStart", "Stop"):
        mood = prev_mood

    if event == "SessionStart":
        parent_id = None
    else:
        incoming_parent = _sanitize_conv_id(
            payload.get("parentConversationId") or payload.get("parent_conversation_id")
        )
        parent_id = (incoming_parent if incoming_parent != conv else None) or prev_parent

    delegated_ts = None
    if delegation_action == "spawn":
        delegated_ts = prev_delegated_ts if prev_delegated_ts is not None else now
    elif delegation_action == "kill_all" or (event == "PreInvocation" and payload.get("invocationNum") == 0) or event == "SessionStart":
        delegated_ts = None
    else:
        delegated_ts = prev_delegated_ts

    model = str(payload.get("modelName") or "").strip()[:80]
    term = str(payload.get("terminationReason") or "")
    err = payload.get("error")
    err_text = str(err or "")

    conv_model = None if event == "SessionStart" else (model or prev_model)
    err_ts = None
    if event == "PostToolUse" and err:
        err_ts = now
    elif event not in ("SessionStart", "PreToolUse", "Stop") and not (event == "PreInvocation" and payload.get("invocationNum") == 0):
        if prev_err_ts is not None and now - prev_err_ts < 4.0:
            err_ts = prev_err_ts

    conv_data: dict[str, object] = {"state": state, "ts": now}
    if mood:
        conv_data["mood"] = mood
    if state in BUSY_STATES:
        conv_data["firstBusyTs"] = prev_first_busy_ts if (prev_state in BUSY_STATES and prev_first_busy_ts) else now
    if delegated_ts is not None:
        conv_data["delegatedTs"] = delegated_ts
    if parent_id:
        conv_data["parent"] = parent_id
    if msg_to and msg_ts is not None:
        conv_data["msgTo"] = msg_to
        conv_data["msgTs"] = msg_ts
    if conv_model:
        conv_data["model"] = conv_model
    if err_ts is not None:
        conv_data["errTs"] = err_ts
    write_json(conv_path, conv_data)

    is_main = not bool(parent_id)
    if event == "Stop":
        if is_quota_error(term, err):
            ttl = WEEKLY_LIMIT_TTL_SEC if WEEKLY_LIMIT_RE.search(err_text) else LIMIT_TTL_SEC
            update_model_limits(HOME, conv_model or "default", True, now, ttl=ttl, track_active=is_main, from_hook=True)
        else:
            if model and not err and term != "ERROR":
                update_model_limits(HOME, model, False, now, track_active=is_main, from_hook=True)
            if term == "ERROR" or err:
                write_json(emotion_path, {"emotion": "error", "ts": now})
            elif term == "USER_CANCELED":
                write_json(emotion_path, {"emotion": "canceled", "ts": now})
            elif term in ("MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED"):
                write_json(emotion_path, {"emotion": "tired", "ts": now})
            elif term == "NO_TOOL_CALL" and prev_state in BUSY_STATES and prev_mood not in ("angry", "sad"):
                write_json(emotion_path, {"emotion": "done", "ts": now})
    elif event == "PostToolUse" and err:
        if is_quota_error("", err, tool=True):
            ttl = WEEKLY_LIMIT_TTL_SEC if WEEKLY_LIMIT_RE.search(err_text) else LIMIT_TTL_SEC
            update_model_limits(HOME, conv_model or "default", True, now, ttl=ttl, track_active=is_main, from_hook=True)
        else:
            write_json(emotion_path, {"emotion": "error", "ts": now})
    elif event in ("PreToolUse", "PostToolUse", "PostInvocation"):
        if model:
            update_model_limits(HOME, model, False, now, track_active=is_main, from_hook=True)
    elif event in ("SessionStart", "PreInvocation"):
        if model and is_main:
            update_model_limits(HOME, model, None, now, track_active=True, from_hook=True)

    notify_launcher()


def main() -> None:
    # If anything below hangs (stdin never closed, a stuck filesystem), exit 0
    # with no output instead of letting Antigravity kill the hook, which would
    # block the tool call.
    watchdog = threading.Timer(WATCHDOG_SEC, os._exit, (0,))
    watchdog.daemon = True
    watchdog.start()
    # hooks.json passes the event name as argv[1]. Older Antigravity builds
    # don't put "hookEventName" in the payload, so argv is the source of truth.
    event = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in EVENT_STATE else None
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if isinstance(payload, dict):
            if event:
                payload["hookEventName"] = event
            else:
                event = payload.get("hookEventName")
            handle(payload)
    except Exception:
        pass
    finally:
        watchdog.cancel()
    # PreToolUse: print nothing. Antigravity reads any JSON here, even "{}",
    # as a decision, and "{}" means DENY: every tool call would be blocked.
    # Every other event takes an empty JSON object as "no changes". If the
    # event is unknown, print nothing: empty stdout is safe for every event.
    if isinstance(event, str) and event in EVENT_STATE and event != "PreToolUse":
        sys.stdout.write("{}")
        sys.stdout.flush()

if __name__ == "__main__":
    main()
