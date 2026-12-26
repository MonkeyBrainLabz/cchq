#!/usr/bin/env python3
"""CCHQ: one local dashboard for chat + voice.

  * CHAT  = a real Claude Code session (Agent SDK) in the agent folder, so CLAUDE.md loads and it is the
            full-detail typed chat. Streams into the page.
  * VOICE = the existing backtalk voice line. This server can start/stop it, types into it (its stdin),
            watches its signal files (.voice_state / .voice_waveform) and tails logs/backtalk.log for the
            spoken transcript. backtalk's own files are never modified.
  * VITALS = read-only facts from the vault and the machine.

Security (this page can drive an agent with permissions bypassed, so it is locked down):
  - binds 127.0.0.1 only
  - every API call must carry the per-launch random token (served only inside the page) AND a Host/Origin of
    this server, which blocks other websites (CSRF) and DNS rebinding
  - the token is never logged

Run with the backtalk venv (it has starlette, uvicorn, sse-starlette, claude-agent-sdk):
    backtalk/.venv/Scripts/python.exe cchq/server.py
Env: JOS_NO_AUTOSTART=1 skips connecting the chat session at launch (UI testing).
"""
from __future__ import annotations

import asyncio
import base64
import codecs
import ctypes
import datetime as dt
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from sse_starlette.sse import EventSourceResponse
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

# Windows reads MIME types from the registry, where .js is often text/plain; pin the right ones.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("application/json", ".json")


class FreshStatic(StaticFiles):
    """Static files that the browser must re-check every load (cheap: the ETag answers 304 when unchanged).
    Without this Chrome guessed the old app.js was still fresh and ran yesterday's copy (2026-12-04: the
    add-on loader never ran, YT Music card stuck on "loading")."""
    def file_response(self, *a, **kw):
        resp = super().file_response(*a, **kw)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


def asset_version() -> str:
    st = Path(__file__).resolve().parent / "static"
    return str(int(max((st / f).stat().st_mtime for f in ("app.js", "orb.js", "style.css"))))

HERE = Path(__file__).resolve().parent

DEFAULTS = {
    "port": 8795,
    "agent_dir": "",               # folder the chat works in; "" = this project
    "vault": "",                   # notes folder; "" = the command center's paths.vaultDir
    "backtalk_dir": "",            # optional voice line; "" = <agent_dir>/backtalk
    "stat": None,                  # optional sidebar number: {"label", "file", "regex" with one group}
    "skill_labels": {},            # {"skill-folder-name": "Button text"}
    "chat_model": None,            # None = the Claude Code default model
    "agy_model": None,             # None = the Antigravity CLI default model
    "default_engine": "claude",    # claude | antigravity | an id from "engines"
    "engines": [],                 # your own agents, see core/README.md "Your own engine"
    "builtin_engines": [],         # "claude" and/or "antigravity"; a fresh install has none until added
    "assistant_name": "",          # name on Claude's replies; "" = "Claude"
    "chat_autostart": False,       # connect the chat session when the server starts
    "show_personal": False,        # Directives panel hides priorities tagged (personal) unless true
    "quick_actions": [
        {"label": "Plan Today",
         "prompt": "Plan today: read Active Priorities and yesterday's daily note, then give me the three best moves."},
    ],
}


def load_cfg() -> dict:
    cfg = dict(DEFAULTS)
    for name in ("cchq.json", "cchq.local.json"):   # .local is yours (gitignored) and wins
        try:
            cfg.update(json.loads((HERE / name).read_text(encoding="utf-8-sig")))   # BOM-safe (PowerShell Set-Content writes one)
        except FileNotFoundError:
            pass
        except ValueError as e:
            print(f"[config] {name} is not valid JSON ({e}); ignoring it", flush=True)
    cfg["agent_dir"] = cfg["agent_dir"] or str(HERE.parent)
    if not cfg["vault"]:
        try:
            v = json.loads((HERE.parent / "config.json").read_text(encoding="utf-8-sig"))["paths"]["vaultDir"]
        except (OSError, ValueError, KeyError, TypeError):
            v = ""
        cfg["vault"] = str(HERE.parent / v[2:]) if v.startswith("./") else (v or cfg["agent_dir"])
    cfg["backtalk_dir"] = cfg["backtalk_dir"] or str(Path(cfg["agent_dir"]) / "backtalk")
    return cfg


CFG = load_cfg()
PORT = int(CFG["port"])
VAULT = Path(CFG["vault"])
BT = Path(CFG["backtalk_dir"])
AGENT = Path(CFG["agent_dir"])
TOKEN = secrets.token_urlsafe(24)
HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
ORIGINS = {f"http://{h}" for h in HOSTS}
INSTANCE_PORT = 8791            # backtalk's own single-instance mutex port

try:
    BT_CFG = json.loads((BT / "backtalk.json").read_text(encoding="utf-8"))
except (OSError, ValueError):
    BT_CFG = {}
VOICE_NAME = str(BT_CFG.get("name") or "Jarvis")   # backtalk's own default: its log tag and hang-up phrase

(HERE / "logs").mkdir(exist_ok=True)


def log(msg: str):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        with open(HERE / "logs" / "cchq.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ───────────────────────────── event hub ─────────────────────────────
class Hub:
    def __init__(self):
        self.subs: set[asyncio.Queue] = set()
        self.entries: "OrderedDict[str, dict]" = OrderedDict()   # transcript, replayed to new pages
        self.snap: dict[str, dict] = {}                          # latest value per snapshot kind
        self._n = 0

    def new_id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}{self._n}"

    def emit(self, kind: str, data):
        msg = {"event": kind, "data": json.dumps(data)}
        for q in list(self.subs):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass

    def snapshot(self, kind: str, data):
        self.snap[kind] = data
        self.emit(kind, data)

    def entry(self, e: dict):
        self.entries[e["id"]] = e
        while len(self.entries) > 300:
            self.entries.popitem(last=False)
        self.emit("entry", e)

    def delta(self, eid: str, text: str):
        e = self.entries.get(eid)
        if e is not None:
            e["text"] += text
        self.emit("delta", {"id": eid, "text": text})

    def patch(self, eid: str, fields: dict):
        e = self.entries.get(eid)
        if e is not None:
            e.update(fields)
        self.emit("patch", {"id": eid, **fields})


hub = Hub()


# ───────────────────────────── machine + vault vitals ─────────────────────────────
def mem_info() -> dict:
    try:
        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MS()
        m.dwLength = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return {"total_gb": round(m.ullTotalPhys / 2**30, 1), "free_gb": round(m.ullAvailPhys / 2**30, 1),
                "used_pct": int(m.dwMemoryLoad)}
    except Exception:
        return {"total_gb": 0, "free_gb": 0, "used_pct": 0}


def read_priorities() -> dict:
    try:
        txt = (VAULT / "Active Priorities.md").read_text(encoding="utf-8", errors="replace")
        sec = txt.split("### Open Tasks", 1)[1].split("###", 1)[0]
    except (OSError, IndexError):
        return {"open": 0, "hidden": 0, "top": []}
    items, hidden = [], 0
    for line in sec.splitlines():
        m = re.match(r"- \[ \] \*\*(.+?)\*\*\s*(?:\(([^)]*)\))?", line)
        if not m:
            continue
        title = m.group(1).strip().rstrip(":")
        tag = (m.group(2) or "").strip()
        if "personal" in tag.lower() and not CFG["show_personal"]:
            hidden += 1
            continue
        items.append({"title": title, "tag": tag.split(",")[0].strip()})
    return {"open": len(items), "hidden": hidden, "top": items[:3]}


def vault_activity(days: int = 14) -> list[int]:
    today = dt.date.today()
    counts = [0] * days
    try:
        for p in VAULT.rglob("*.md"):
            if ".obsidian" in p.parts:
                continue
            try:
                d = dt.date.fromtimestamp(p.stat().st_mtime)
            except OSError:
                continue
            k = (today - d).days
            if 0 <= k < days:
                counts[days - 1 - k] += 1
    except OSError:
        pass
    return counts


def today_sessions() -> int:
    d = dt.date.today()
    p = VAULT / "01 - Daily Notes" / f"{d:%m} - {d:%B} {d:%Y}" / f"{d:%Y-%m-%d}.md"
    try:
        return sum(1 for ln in p.read_text(encoding="utf-8", errors="replace").splitlines() if ln.startswith("## Session"))
    except OSError:
        return 0


_stat_cache = {"mtime": 0.0, "value": None}


def custom_stat() -> dict | None:
    """The optional sidebar number: the first regex group found in a file you choose."""
    conf = CFG.get("stat")
    if not isinstance(conf, dict) or not conf.get("file") or not conf.get("regex"):
        return None
    try:
        p = Path(conf["file"])
        mt = p.stat().st_mtime
        if mt != _stat_cache["mtime"]:
            m = re.search(str(conf["regex"]).encode(), p.read_bytes())
            _stat_cache.update(mtime=mt, value=m.group(1).decode() if m else None)
    except (OSError, re.error, IndexError):
        return None
    return {"label": str(conf.get("label") or "Stat"), "value": _stat_cache["value"]}


def parse_frontmatter(text: str) -> dict:
    out = {}
    if text.startswith("---"):
        for ln in text.split("---", 2)[1].splitlines():
            if ":" in ln:
                k, v = ln.split(":", 1)
                out[k.strip()] = v.strip()
    return out


def list_skills() -> dict:
    proj = []
    for sk in sorted((AGENT / ".claude" / "skills").glob("*/SKILL.md")):
        try:
            meta = parse_frontmatter(sk.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        name = meta.get("name", sk.parent.name)
        proj.append({"name": name, "label": CFG["skill_labels"].get(name, ""), "desc": meta.get("description", "")[:160]})
    synced = Path.home() / ".claude" / "skills" / "synced"
    other = sum(1 for _ in synced.glob("*/*/SKILL.md")) if synced.exists() else 0
    return {"project": proj, "other": other, "quick": CFG.get("quick_actions", [])}


def compute_vitals() -> dict:
    return {"stat": custom_stat(), "activity": vault_activity(), "sessions": today_sessions(),
            "priorities": read_priorities(), "skills": list_skills()}


# ───────────────────────────── voice: signal bus + log tail + process ─────────────────────────────
STATES = {"idle", "listening", "thinking", "speaking"}


def read_bus() -> dict:
    try:
        state = (BT / ".voice_state").read_text().strip().lower()
        if state not in STATES:
            state = "idle"
    except OSError:
        state = "idle"
    level, samples = 0.0, []
    try:
        payload = json.loads((BT / ".voice_waveform").read_text())
        if time.time() - float(payload.get("ts", 0)) < 0.6:
            raw = [float(s) for s in (payload.get("samples") or [])[:64]]
            if raw:
                state = "speaking"
                samples = [round(max(-1.0, min(1.0, s / 32768.0)), 3) for s in raw]
                level = round(min(1.0, (sum(abs(s) for s in raw) / len(raw)) / 3000.0), 3)
    except (OSError, ValueError, TypeError):
        pass
    return {"state": state, "level": level, "samples": samples}


async def bus_loop():
    last = None
    while True:
        b = read_bus()
        key = (b["state"], round(b["level"], 2))
        if key != last or b["state"] == "speaking":
            hub.snapshot("bus", b)
            last = key
        await asyncio.sleep(0.09 if b["state"] == "speaking" else 0.25)


LOG_LINE = re.compile(r"^(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d) \[([^\]]+)\]\s+(.*)$")
_FIRST = re.compile(r"^\(\d+(?:\.\d+)?s to first\)\s*")
_DIRS = re.compile(r"\s*<directions:.*?>\s*$")


_JOB = None


def _bind_to_job(proc):
    """Tie the voice child to this server with a Windows Job Object (KILL_ON_JOB_CLOSE). backtalk ignores EOF on
    its stdin, so without this, closing the server console would orphan a hidden voice line holding the mic and
    port 8791. The job handle is only ever closed by Windows when this process dies, which then kills the child."""
    global _JOB
    try:
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.OpenProcess.restype = wintypes.HANDLE
        if _JOB is None:
            class BASIC(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class IOC(ctypes.Structure):
                _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

            class EXT(ctypes.Structure):
                _fields_ = [("Basic", BASIC), ("Io", IOC), ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t)]
            job = k32.CreateJobObjectW(None, None)
            info = EXT()
            info.Basic.LimitFlags = 0x2000            # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                raise OSError(ctypes.get_last_error())
            _JOB = job
        h = k32.OpenProcess(0x0101, False, proc.pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        ok = k32.AssignProcessToJobObject(_JOB, h)
        k32.CloseHandle(h)
        if not ok:
            raise OSError(ctypes.get_last_error())
    except Exception as e:
        log(f"[voice] could not tie the voice line to the server ({e!r}); closing the server may leave it running")


class VoiceLine:
    """Owns the backtalk child process when started from here; otherwise only observes."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.ready = False
        self.started_at = 0.0
        self.engine = "claude"       # claude | antigravity
        self.tail: deque[str] = deque(maxlen=60)

    def running_ours(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @staticmethod
    def running_any() -> bool:
        s = socket.socket()
        s.settimeout(0.2)
        try:
            return s.connect_ex(("127.0.0.1", INSTANCE_PORT)) == 0
        finally:
            s.close()

    def status(self) -> dict:
        ours = self.running_ours()
        mode = "ours" if ours else ("external" if self.running_any() else "off")
        if not ours:
            self.ready = self.ready and mode == "external"
        return {"mode": mode, "ready": self.ready, "pid": self.proc.pid if ours else None,
                "stopping": ours and getattr(self, "stopping", None) is self.proc,
                "engine": self.engine,
                "ptt": str(BT_CFG.get("ptt_key", "home")), "mic": str(BT_CFG.get("mic_mode", "ptt"))}

    def start(self, engine: str | None = None, model: str | None = None) -> str:
        if self.running_ours() or self.running_any():
            return "already running"
        if engine in ("claude", "antigravity"):
            self.engine = engine
        py = BT / ".venv" / "Scripts" / "python.exe"
        if not py.exists():
            return "Voice needs backtalk (github.com/jaredrhod/backtalk). Install it, then set backtalk_dir in core/cchq.local.json."
        cmd = [str(py), "-m", "backtalk.main"]
        if self.engine == "antigravity":
            cmd += ["--engine", "antigravity"]
            if model:
                cmd += ["--model", model]
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        flags = 0x08000000 | 0x00000200            # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        self.proc = subprocess.Popen(cmd, cwd=str(BT), stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, creationflags=flags)
        self.ready, self.started_at = False, time.time()
        _bind_to_job(self.proc)
        threading.Thread(target=self._drain, args=(self.proc,), daemon=True).start()
        log(f"[voice] started backtalk pid {self.proc.pid} engine={self.engine}")
        return "ok"

    def _drain(self, proc):
        try:
            for raw in iter(proc.stdout.readline, b""):
                self.tail.append(raw.decode("utf-8", "replace").rstrip())
        except Exception:
            pass

    def say(self, text: str) -> str:
        if not self.running_ours():
            return "voice line is not running from here"
        try:
            self.proc.stdin.write((" ".join(text.split()) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
            return "ok"
        except OSError as e:
            return f"write failed: {e}"

    def stop(self) -> str:
        if not self.running_ours():
            return "not running from here"
        self.stopping = self.proc
        self.say(f"goodbye {VOICE_NAME.lower()}")

        def reaper(p):
            try:
                p.wait(timeout=25)
            except subprocess.TimeoutExpired:
                p.terminate()
        threading.Thread(target=reaper, args=(self.proc,), daemon=True).start()
        return "ok"

    def kill(self):
        if self.running_ours():
            try:
                self.proc.terminate()
            except OSError:
                pass


voice = VoiceLine()


async def voice_loop():
    last = None
    while True:
        st = voice.status()
        if st != last:
            hub.snapshot("voice", st)
            last = st
        await asyncio.sleep(1.5)


async def log_loop():
    path = BT / "logs" / "backtalk.log"
    try:
        pos = path.stat().st_size
    except OSError:
        pos = 0
    carry = b""
    last_ass: dict | None = None            # the voice reply entry still accepting sentences
    while True:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        if size < pos:
            pos = 0
        if size > pos:
            try:
                with open(path, "rb") as f:
                    f.seek(pos)
                    data = f.read(size - pos)
                pos = size
            except OSError:
                data = b""
            carry += data
            *lines, carry = carry.split(b"\n")
            for raw in lines:
                m = LOG_LINE.match(raw.decode("utf-8", "replace").rstrip("\r"))
                if not m:
                    continue
                tag, text = m.group(3), m.group(4).strip()
                now = time.time()
                if tag.lower() == "you":
                    last_ass = None
                    hub.entry({"id": hub.new_id("v"), "ch": "voice", "who": "you", "text": text, "ts": now})
                elif tag == VOICE_NAME:
                    text = _DIRS.sub("", _FIRST.sub("", text)).strip()
                    if not text:
                        continue
                    if last_ass is not None and now - last_ass["ts"] < 8:
                        last_ass["ts"] = now
                        hub.delta(last_ass["id"], " " + text)
                    else:
                        last_ass = {"id": hub.new_id("v"), "ch": "voice", "who": "agent", "engine": voice.engine, "text": text, "ts": now}
                        hub.entry(last_ass)
                elif tag.lower() == "backtalk":
                    if "brain warm" in text:
                        voice.ready = True
                    elif "hung up" in text or "BRAIN CONNECT" in text:
                        voice.ready = False
                        if "BRAIN CONNECT" in text:
                            hub.emit("notice", {"kind": "error", "text": "Voice line could not reach its brain: " + text[:140]})
                    hub.snapshot("voice", voice.status())
        await asyncio.sleep(0.3)


# ───────────────────────────── chat: a real Claude Code session ─────────────────────────────
APPEND = ("You are running inside the CCHQ dashboard, the typed chat channel. Your replies render as markdown "
          "in a chat panel on the user's screen. A separate voice line (backtalk) may be running as its own session "
          "at the same time; the vault is the memory you share with it. The dashboard shows each tool call you make "
          "live in an activity feed. AskUserQuestion works here: it renders as clickable buttons. Images the user "
          "pastes arrive as image blocks in their message.")
WARM = "Session start from the CCHQ dashboard (typed channel). Run your normal startup, then greet me."
IMG_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
THUMB_RE = re.compile(r"^data:image/jpeg;base64,[A-Za-z0-9+/=]+$")


def _clip(s, n: int) -> str:
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[:n] + f"\n… ({len(s) - n:,} more chars)"


def _short(p) -> str:
    parts = str(p).replace("\\", "/").rstrip("/").split("/")
    return "/".join(parts[-3:]) if len(parts) > 3 else str(p).replace("\\", "/")


def tool_view(name: str, inp: dict) -> tuple[str, dict]:
    """One-line summary + expandable detail for the activity feed. Detail is plain text (the page escapes it)."""
    inp = inp if isinstance(inp, dict) else {}
    fp = inp.get("file_path") or inp.get("notebook_path") or ""
    if name in ("Bash", "PowerShell"):
        cmd = str(inp.get("command", ""))
        first = cmd.strip().splitlines()[0] if cmd.strip() else name
        why = f"# {inp['description']}\n" if inp.get("description") else ""
        return first[:160], {"kind": "code", "text": why + _clip(cmd, 4000)}
    if name == "Edit":
        return _short(fp), {"kind": "diff", "old": _clip(inp.get("old_string"), 3000), "new": _clip(inp.get("new_string"), 3000)}
    if name == "Write":
        return _short(fp), {"kind": "code", "text": _clip(inp.get("content"), 3000)}
    if name == "Read":
        extra = f"  (from line {inp['offset']})" if inp.get("offset") else ""
        return _short(fp) + extra, {}
    if name in ("Grep", "Glob"):
        where = f"  in {_short(inp['path'])}" if inp.get("path") else ""
        return f"{inp.get('pattern', '')}{where}"[:160], {}
    if name == "WebFetch":
        return str(inp.get("url", ""))[:160], {}
    if name == "WebSearch":
        return str(inp.get("query", ""))[:160], {}
    if name in ("Agent", "Task"):
        return str(inp.get("description", "subagent"))[:160], {"kind": "code", "text": _clip(inp.get("prompt"), 3000)}
    if name == "Skill":
        return str(inp.get("skill", "")), {}
    if name == "AskUserQuestion":
        qs = inp.get("questions") or []
        return (str(qs[0].get("question", "")) if qs else "question")[:160], {}
    raw = json.dumps(inp, ensure_ascii=False)
    return raw[:160], ({"kind": "code", "text": _clip(raw, 3000)} if len(raw) > 160 else {})


def result_text(content) -> str:
    if isinstance(content, list):
        out = []
        for c in content:
            if isinstance(c, dict):
                out.append(c.get("text", "") if c.get("type") == "text" else f"[{c.get('type', 'block')}]")
        content = "\n".join(out)
    return _clip(content, 2500)


def _save_live_usage(engine: str, data: dict) -> None:
    """Persist latest per-engine usage snapshot so the parent Command Center can read it live."""
    if not data:
        return
    path = HERE / "logs" / "live-usage.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        cur = {}
        if path.exists():
            try:
                cur = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(cur, dict):
                    cur = {}
            except Exception:
                cur = {}
        cur[engine] = {**data, "engine": engine, "updatedAt": time.time()}
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


class Chat:
    def __init__(self):
        self.client = None
        self.status = "off"          # off | connecting | ready | busy | error
        self.detail = ""
        self.q: asyncio.Queue = asyncio.Queue()
        self.cur: asyncio.Task | None = None
        self.worker: asyncio.Task | None = None
        self.dirty = False
        self.turns = 0
        self.model: str | None = CFG["chat_model"]   # None = the Claude Code default; changed live from the page picker
        self.asks: dict[str, dict] = {}          # pending AskUserQuestion calls waiting on the page

    # ── AskUserQuestion: the CLI routes it to can_use_tool even with permissions bypassed (backtalk proved it);
    #    we show it on the page and hand back {"answers": {question text: label | [labels]}}.
    def _push_asks(self):
        hub.snapshot("asks", [{"id": a["id"], "questions": a["questions"]} for a in self.asks.values()])

    async def _gate(self, tool, inp, ctx):
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny
        if tool != "AskUserQuestion":
            return PermissionResultAllow(behavior="allow")
        qid = hub.new_id("q")
        fut = asyncio.get_running_loop().create_future()
        self.asks[qid] = {"id": qid, "questions": (inp or {}).get("questions") or [], "fut": fut}
        self._push_asks()
        try:
            res = await asyncio.wait_for(fut, 1800)
        except asyncio.TimeoutError:
            res = None
        finally:
            self.asks.pop(qid, None)
            self._push_asks()
        if not res:
            return PermissionResultDeny(behavior="deny", interrupt=False,
                                        message="The user closed the question box without answering. Ask in plain text in your reply instead.")
        lines = [f"{q} → {', '.join(a) if isinstance(a, list) else a}" for q, a in res.items()]
        hub.entry({"id": hub.new_id("c"), "ch": "chat", "who": "you", "text": "\n".join(lines), "ts": time.time()})
        return PermissionResultAllow(behavior="allow", updated_input={**inp, "answers": res})

    def answer(self, qid: str, answers) -> str:
        a = self.asks.get(qid)
        if a is None or a["fut"].done():
            return "that question is no longer open"
        if answers is None:
            a["fut"].set_result(None)
            return "ok"
        known = {str(q.get("question", "")): q for q in a["questions"] if isinstance(q, dict)}
        clean = {}
        for q, v in (answers or {}).items():
            if q not in known:
                continue
            if isinstance(v, list) and known[q].get("multiSelect"):
                v = [str(x)[:2000] for x in v if str(x).strip()][:6]
                if v:
                    clean[q] = v
            elif str(v).strip():
                clean[q] = str(v)[:4000]
        if not clean:
            return "no answers"
        a["fut"].set_result(clean)
        return "ok"

    def _drop_asks(self):
        for a in list(self.asks.values()):
            if not a["fut"].done():
                a["fut"].set_result(None)

    def set_status(self, st: str, detail: str = ""):
        self.status, self.detail = st, detail
        if ENGINE["active"] == "claude":
            hub.snapshot("chat", {"status": st, "detail": detail, "turns": self.turns, "engine": "claude"})

    def _opts(self):
        from claude_agent_sdk import ClaudeAgentOptions
        return ClaudeAgentOptions(
            cwd=str(AGENT), model=self.model,
            system_prompt={"type": "preset", "preset": "claude_code", "append": APPEND},
            include_partial_messages=True, permission_mode="bypassPermissions",
            add_dirs=[str(VAULT)], setting_sources=["user", "project", "local"], can_use_tool=self._gate,
            max_buffer_size=64 * 1024 * 1024)   # SDK default 1 MB: one screenshot/image tool result over it killed the turn

    def begin(self):
        self.worker = asyncio.create_task(self._worker())

    async def set_model(self, model: str | None) -> str:
        """Switch the live session's model (SDK control request, no reconnect). New/rebuilt sessions use it too."""
        if self.client is not None:
            try:
                await asyncio.wait_for(self.client.set_model(model), 15)
            except Exception as e:
                log(f"[chat] set_model({model!r}) failed: {e!r}")
                return f"could not switch model: {e!r}"[:200]
        self.model = model
        return "ok"

    async def start(self, warm: bool = True):
        from claude_agent_sdk import ClaudeSDKClient
        self.set_status("connecting")
        try:
            self.client = ClaudeSDKClient(options=self._opts())
            await asyncio.wait_for(self.client.connect(), 120)
            self.dirty = False
            self.set_status("ready")
            if warm:
                self.q.put_nowait((WARM, True, None, None))
        except Exception as e:
            self.client = None
            self.set_status("error", repr(e)[:200])
            log(f"[chat] connect failed: {e!r}")

    async def close(self):
        self._drop_asks()
        if self.cur and not self.cur.done():
            self.cur.cancel()
        if self.client is not None:
            try:
                await asyncio.wait_for(self.client.disconnect(), 5)
            except Exception:
                pass
            self.client = None
        self.set_status("off")

    async def send(self, text: str, hidden: bool = False, images=None, thumbs=None):
        if self.client is None and self.status != "connecting":
            await self.start(warm=False)
        self.q.put_nowait((text, hidden, images, thumbs))

    async def stop(self):
        while not self.q.empty():        # Stop and New also drop whatever is still waiting
            self.q.get_nowait()
        self._drop_asks()
        if self.cur and not self.cur.done():
            self.cur.cancel()
            if self.client is not None:
                try:
                    await asyncio.wait_for(self.client.interrupt(), 5)
                except Exception:
                    pass

    async def reset(self):
        await self.close()
        hub.entry({"id": hub.new_id("s"), "ch": "sys", "who": "sys", "text": "New chat session", "ts": time.time()})
        await self.start(warm=True)

    async def _worker(self):
        while True:
            text, hidden, images, thumbs = await self.q.get()
            waited = 0.0
            while (self.client is None or self.status == "connecting") and waited < 150:
                await asyncio.sleep(0.25)
                waited += 0.25
            if self.client is None:
                hub.emit("notice", {"kind": "error", "text": "Chat session is not connected."})
                continue
            self.cur = asyncio.create_task(self._turn(text, hidden, images, thumbs))
            try:
                await self.cur
            except asyncio.CancelledError:
                if not self.cur.cancelled():
                    raise
            except Exception as e:
                log(f"[chat] turn failed: {e!r}")
                self.set_status("error", repr(e)[:200])
                hub.emit("notice", {"kind": "error", "text": f"Chat error: {e!r}"[:200]})

    async def _realign(self):
        """After a cancelled turn the SDK pipe holds that turn's leftovers: drain through its ResultMessage."""
        if not self.dirty:
            return
        try:
            await asyncio.wait_for(self.client.interrupt(), 5)
        except Exception:
            pass

        async def drain():
            async for msg in self.client.receive_response():
                if type(msg).__name__ == "ResultMessage":
                    break
        try:
            await asyncio.wait_for(drain(), 8)
            self.dirty = False
        except Exception:
            log("[chat] stream desynced; rebuilding the session")
            try:
                await self.client.disconnect()
            except Exception:
                pass
            self.client = None
            await self.start(warm=False)

    async def _turn(self, text: str, hidden: bool, images=None, thumbs=None):
        await self._realign()
        if self.client is None:
            raise RuntimeError("chat session is not connected")
        self.set_status("busy")
        self.dirty = True
        if not hidden:
            e = {"id": hub.new_id("c"), "ch": "chat", "who": "you", "text": text, "ts": time.time()}
            if thumbs:
                e["imgs"] = thumbs
            hub.entry(e)
        aid, started = hub.new_id("c"), False
        spoke = False
        tools: dict[str, str] = {}             # tool_use_id -> feed entry id
        if images:
            content = [{"type": "image", "source": {"type": "base64", "media_type": m, "data": d}} for m, d in images]
            content.append({"type": "text", "text": text or "Look at this."})

            async def one():
                yield {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}
            await self.client.query(one())
        else:
            await self.client.query(text)
        async for msg in self.client.receive_response():
            t = type(msg).__name__
            if t == "StreamEvent":
                if getattr(msg, "parent_tool_use_id", None):
                    continue                      # a subagent's own narration: its tool calls still show below
                ev = getattr(msg, "event", {}) or {}
                if ev.get("type") == "content_block_delta":
                    d = ev.get("delta") or {}
                    if d.get("type") == "text_delta" and d.get("text"):
                        if not started:
                            hub.entry({"id": aid, "ch": "chat", "who": "agent", "text": "", "ts": time.time()})
                            started = spoke = True
                        hub.delta(aid, d["text"])
            elif t == "AssistantMessage":
                for b in msg.content:
                    if type(b).__name__ != "ToolUseBlock":
                        continue
                    summary, detail = tool_view(b.name, b.input)
                    eid = hub.new_id("t")
                    tools[b.id] = eid
                    hub.entry({"id": eid, "ch": "tool", "who": "tool", "name": b.name, "text": summary,
                               "detail": detail, "state": "run", "sub": bool(msg.parent_tool_use_id), "ts": time.time()})
                    hub.emit("tool", {"name": b.name, "summary": summary})
                    started, aid = False, hub.new_id("c")   # text after a tool call starts a fresh bubble, in order
            elif t == "UserMessage" and isinstance(msg.content, list):
                for b in msg.content:
                    if type(b).__name__ == "ToolResultBlock" and b.tool_use_id in tools:
                        hub.patch(tools[b.tool_use_id], {"state": "err" if b.is_error else "ok", "out": result_text(b.content)})
            elif t == "ResultMessage":
                why = claude_error(msg, spoke)
                if why:                                # errors such as "Not logged in" never stream, so say them here
                    hub.entry({"id": hub.new_id("c"), "ch": "chat", "who": "agent", "text": why, "ts": time.time()})
                self.dirty = False
                self.turns += 1
                break
        self.set_status("ready")
        asyncio.create_task(self.pull_usage())

    async def pull_usage(self) -> dict:
        """Ask the CLI how much of the plan is spent. Reaches past the SDK's public surface (same trick backtalk
        uses): it can stop working without anyone doing anything wrong, so every failure is swallowed."""
        if self.client is None:
            return {}
        try:
            usage = await asyncio.wait_for(self.client._query._send_control_request({"subtype": "get_usage"}), 5)
            out = {}
            for window in ("five_hour", "seven_day"):
                w = (usage.get("rate_limits") or {}).get(window)
                if not w:
                    continue
                pct = w.get("utilization")
                if pct is None:
                    pct = w.get("used_percentage")
                resets = w.get("resets_at")
                if isinstance(resets, str):
                    resets = int(dt.datetime.fromisoformat(resets).timestamp())
                out[window] = {"pct": pct, "resets": resets}
            if out:
                _save_live_usage("claude", out)
            if out and ENGINE["active"] == "claude":
                hub.snapshot("usage", {**out, "engine": "claude"})
            elif not out and not getattr(self, "_usage_logged", False):
                self._usage_logged = True
                log(f"[usage] no rate_limits in reply; keys={list(usage)[:12] if isinstance(usage, dict) else type(usage).__name__}")
            return out
        except Exception as e:
            if not getattr(self, "_usage_logged", False):
                self._usage_logged = True
                log(f"[usage] get_usage failed: {e!r}"[:300])
            return {}


AGY_MISSING = "The Antigravity CLI (agy) isn't installed on this PC. Install it, sign in, then add it again."


def claude_error(result, spoke: bool) -> str:
    """What to tell the user when a Claude turn failed without streaming a word about it."""
    if spoke or not getattr(result, "is_error", False):
        return ""
    why = str(getattr(result, "result", "") or "; ".join(getattr(result, "errors", None) or []) or "Claude returned an error.")
    if "/login" in why or "not logged in" in why.lower():
        install = "" if shutil.which("claude") else "Install Claude Code first (claude.com/claude-code). "
        why += f"\nTo sign in: {install}Open a terminal on this PC, run `claude`, type /login, then press New here."
    return why


class AgyChat:
    """Antigravity CLI (agy) chat backend using --output-format stream-json."""

    label = "Antigravity"

    def __init__(self):
        self.conv_id: str | None = None
        self.model: str | None = CFG.get("agy_model")
        self.status = "ready"        # ready | busy | error | off
        self.detail = ""
        self.q: asyncio.Queue = asyncio.Queue()
        self.cur: asyncio.Task | None = None
        self.proc: asyncio.subprocess.Process | None = None
        self.worker: asyncio.Task | None = None
        self.turns = 0

    def set_status(self, st: str, detail: str = ""):
        self.status, self.detail = st, detail
        if ENGINE["active"] == "antigravity":
            hub.snapshot("chat", {"status": st, "detail": detail, "turns": self.turns, "engine": "antigravity"})

    def begin(self):
        self.worker = asyncio.create_task(self._worker())

    async def close(self):
        await self.stop()
        self.set_status("off")

    async def send(self, text: str, hidden: bool = False, images=None, thumbs=None):
        self.q.put_nowait((text, hidden, images, thumbs))

    async def stop(self):
        while not self.q.empty():        # Stop and New also drop whatever is still waiting
            self.q.get_nowait()
        if self.proc is not None and self.proc.returncode is None:
            try:
                self.proc.terminate()
            except OSError:
                pass
        if self.cur and not self.cur.done():
            self.cur.cancel()
        if self.status == "busy":
            self.set_status("ready")

    async def reset(self):
        await self.stop()
        self.conv_id = None
        self.turns = 0
        hub.entry({"id": hub.new_id("s"), "ch": "sys", "who": "sys", "text": "New Antigravity session", "ts": time.time()})
        self.set_status("ready")

    def answer(self, qid: str, answers) -> str:
        return "no open question"

    async def _worker(self):
        while True:
            text, hidden, images, thumbs = await self.q.get()
            self.cur = asyncio.create_task(self._turn(text, hidden, images, thumbs))
            try:
                await self.cur
            except asyncio.CancelledError:
                if not self.cur.cancelled():
                    raise
                self.set_status("ready")
            except Exception as e:
                log(f"[{self.label}] turn failed: {e!r}")
                self.set_status("error", repr(e)[:200])
                hub.emit("notice", {"kind": "error", "text": f"{self.label}: {e}"[:300]})
                hub.entry({"id": hub.new_id("s"), "ch": "sys", "who": "sys", "text": f"{self.label}: {e}"[:400], "ts": time.time()})

    def _save_images(self, images) -> list[str]:
        up = HERE / "logs" / "uploads"
        up.mkdir(exist_ok=True)
        paths = []
        ext_map = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}
        for idx, (mtype, b64) in enumerate(images):
            p = up / f"img_{int(time.time() * 1000)}_{idx}{ext_map.get(mtype, '.png')}"
            p.write_bytes(base64.b64decode(b64))
            paths.append(str(p))
        return paths

    async def _turn(self, text: str, hidden: bool, images=None, thumbs=None):
        self.set_status("busy")
        if not hidden:
            e = {"id": hub.new_id("c"), "ch": "chat", "who": "you", "text": text, "ts": time.time()}
            if thumbs:
                e["imgs"] = thumbs
            hub.entry(e)
        prompt = text or "Look at the attached image(s)."
        if images:
            paths = await asyncio.to_thread(self._save_images, images)
            prompt = f"[Attached image(s) saved locally: {', '.join(paths)}]\n\n{prompt}"
        if not self.conv_id:
            prompt = f"[Context: {APPEND}]\n\n{prompt}"

        cmd = [
            "agy",
            "--output-format", "stream-json",
            "--dangerously-skip-permissions",
            "--add-dir", str(VAULT),
        ]
        if self.conv_id:
            cmd += ["--conversation", self.conv_id]
        if self.model:
            cmd += ["--model", self.model]
        cmd.append(f"--print={prompt}")

        aid, started = hub.new_id("c"), False
        steps: dict[int, str] = {}
        flags = 0x08000000  # CREATE_NO_WINDOW
        if not shutil.which("agy"):
            raise RuntimeError(AGY_MISSING)
        self.proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(AGENT),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=flags,
        )
        try:
            assert self.proc.stdout is not None
            while True:
                raw = await self.proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                kind = ev.get("event")
                if kind == "init":
                    cid = ev.get("conversation_id")
                    if cid:
                        self.conv_id = cid
                elif kind == "step_update":
                    su = ev.get("step_update") or {}
                    st = su.get("step_type") or ""
                    idx = su.get("step_index")
                    state = su.get("state") or ""
                    if st == "agent_response":
                        delta = su.get("text_delta") or ""
                        if delta:
                            if not started:
                                hub.entry({"id": aid, "ch": "chat", "who": "agent", "engine": "antigravity", "text": "", "ts": time.time()})
                                started = True
                            hub.delta(aid, delta)
                    elif st.lower() not in ("user_input", "thought", "system_message", ""):
                        tname = su.get("tool_name") or st
                        summary = str(su.get("summary") or su.get("text_delta") or tname)[:160]
                        if idx not in steps:
                            eid = hub.new_id("t")
                            steps[idx] = eid
                            hub.entry({"id": eid, "ch": "tool", "who": "tool", "name": tname, "text": summary,
                                       "detail": {}, "state": "run", "sub": False, "ts": time.time()})
                            hub.emit("tool", {"name": tname, "summary": summary})
                            started, aid = False, hub.new_id("c")
                        if state == "DONE" and idx in steps:
                            hub.patch(steps[idx], {"state": "err" if su.get("error") else "ok"})
                elif kind == "result":
                    res = ev.get("result") or {}
                    if res.get("conversation_id"):
                        self.conv_id = res["conversation_id"]
                    if not started and res.get("response"):
                        hub.entry({"id": aid, "ch": "chat", "who": "agent", "engine": "antigravity", "text": str(res["response"]).strip(), "ts": time.time()})
                        started = True
                    self.turns += 1
            await self.proc.wait()
            if self.proc.returncode and not started:
                err_txt = ""
                if self.proc.stderr is not None:
                    err_txt = (await self.proc.stderr.read()).decode("utf-8", "replace").strip()
                raise RuntimeError(err_txt[:200] or f"agy exited with code {self.proc.returncode}")
        finally:
            self.proc = None
        self.set_status("ready")
        asyncio.create_task(self.pull_usage())

    async def pull_usage(self) -> list[dict]:
        rows: list[dict] = []
        try:
            proc = await asyncio.create_subprocess_exec(
                "agy", "usage",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=0x08000000,
            )
            out_b, _ = await asyncio.wait_for(proc.communicate(), 15)
            out = {}
            for line in out_b.decode("utf-8", "replace").splitlines():
                parts = [p.strip() for p in line.split("\t")]
                if len(parts) < 3:
                    continue
                m = re.search(r"(\d+(?:\.\d+)?)\s*%", parts[2])
                if not m:
                    continue
                remaining = max(0.0, min(100.0, float(m.group(1))))
                used = max(0.0, min(100.0, 100.0 - remaining))
                resets = None
                if len(parts) >= 4 and parts[3]:
                    try:
                        ts = int(dt.datetime.fromisoformat(parts[3].replace("Z", "+00:00")).timestamp())
                        if ts > 0:
                            resets = ts
                    except ValueError:
                        pass
                rows.append({"group": parts[0], "window": parts[1], "used": used, "remaining": remaining, "resets": resets})
                if parts[0].lower() == "gemini models":
                    if "weekly" in parts[1].lower():
                        out["seven_day"] = {"pct": used, "resets": resets}
                    elif "five hour" in parts[1].lower():
                        out["five_hour"] = {"pct": used, "resets": resets}
            if out:
                _save_live_usage("antigravity", out)
            if out and ENGINE["active"] == "antigravity":
                hub.snapshot("usage", {**out, "engine": "antigravity"})
        except Exception as e:
            log(f"[agy-usage] {e!r}"[:200])
        return rows


CLAUDE_MODELS = [
    {"id": "", "label": "Default (settings)"},
    {"id": "claude-fable-5-2", "label": "Fable 5.2"},
    {"id": "claude-opus-5-5", "label": "Opus 5.5"},
    {"id": "claude-sonnet-5-5", "label": "Sonnet 5.5"},
    {"id": "claude-haiku-5-5", "label": "Haiku 5.5"},
]

AGY_MODELS_FALLBACK = [
    {"id": "", "label": "Default (CLI)"},
    {"id": "gemini-4-neon-medium", "label": "Gemini 4 Neon (Medium)"},
    {"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)"},
    {"id": "gemini-4-neon-low", "label": "Gemini 4 Neon (Low)"},
    {"id": "gemini-4-carbon-high", "label": "Gemini 4 Carbon (High)"},
    {"id": "gemini-4-carbon-medium", "label": "Gemini 4 Carbon (Medium)"},
    {"id": "gemini-4-hydrogen-medium", "label": "Gemini 4 Hydrogen (Medium)"},
    {"id": "gemini-4-hydrogen-low", "label": "Gemini 4 Hydrogen (Low)"},
    {"id": "gemini-pro-orchestrator-neon", "label": "Orchestrator (Neon)"},
    {"id": "gemini-pro-orchestrator", "label": "Orchestrator (Carbon)"},
]
AGY_MODELS: list[dict] = list(AGY_MODELS_FALLBACK)


async def load_agy_models():
    global AGY_MODELS
    try:
        proc = await asyncio.create_subprocess_exec(
            "agy", "models",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=0x08000000,
        )
        out_b, _ = await asyncio.wait_for(proc.communicate(), 15)
        parsed = [{"id": "", "label": "Default (CLI)"}]
        for line in out_b.decode("utf-8", "replace").splitlines():
            parts = [p.strip() for p in line.split("\t")]
            if len(parts) >= 2 and parts[0] and not parts[0].lower().startswith("fetching"):
                parsed.append({"id": parts[0], "label": parts[1]})
        if len(parsed) > 1:
            AGY_MODELS = parsed
            push_engine()
    except Exception as e:
        log(f"[agy-models] {e!r}"[:200])


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\r(?!\n)")
CUSTOM_CONTEXT = "You are chatting inside a local dashboard. Your replies render as markdown."
HISTORY_CHARS = 24_000


def engine_specs(raw) -> list[dict]:
    """Valid "engines" entries: {"id", "label"?, and "command": [exe, args...] or "url" + "model"}.
    These come only from the config files on disk; nothing in the web page can add or change one."""
    out, seen = [], {"claude", "antigravity"}
    for e in raw if isinstance(raw, list) else []:
        if not isinstance(e, dict):
            continue
        eid = str(e.get("id") or "").strip().lower()
        cmd, url = e.get("command"), str(e.get("url") or "")
        ok_cmd = isinstance(cmd, list) and bool(cmd) and all(isinstance(a, str) for a in cmd)
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,23}", eid) or eid in seen or not (ok_cmd or url.startswith(("http://", "https://"))):
            log(f"[engines] skipped a bad or duplicate entry: {eid or '(no id)'}")
            continue
        seen.add(eid)
        out.append({**e, "id": eid, "label": str(e.get("label") or eid)[:30]})
    return out


# Engines added from the page ("+" button). Kept in your user profile, outside the project, so keys never reach git.
ENGINE_STORE = Path(os.environ.get("MBL_ENGINES_FILE")
                    or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "MBLCommandCenter" / "engines.json")


def stored_engines() -> list[dict]:
    try:
        data = json.loads(ENGINE_STORE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    # url engines only: the page can never cause a program to be run
    return [{k: e[k] for k in ("id", "label", "url", "model", "key", "hidden", "checked") if k in e}
            for e in data if isinstance(e, dict) and e.get("url")] if isinstance(data, list) else []


def save_engines(entries: list[dict]):
    ENGINE_STORE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = ENGINE_STORE.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        f.write(json.dumps(entries, indent=2))
    os.replace(tmp, ENGINE_STORE)


BUILTINS = {"claude": "Claude", "antigravity": "Antigravity"}


def _builtin_store() -> Path:
    return ENGINE_STORE.with_name("builtins.json")


def enabled_builtins() -> list[str]:
    """What the page saved, else the config. A fresh install has neither: no agents until one is added."""
    try:
        chosen = json.loads(_builtin_store().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        chosen = CFG.get("builtin_engines")
    return [b for b in BUILTINS if isinstance(chosen, list) and b in chosen]


def set_builtin(eid: str, on: bool):
    chosen = [b for b in BUILTINS if (on if b == eid else b in enabled_builtins())]
    _builtin_store().parent.mkdir(parents=True, exist_ok=True)
    _builtin_store().write_text(json.dumps(chosen), encoding="utf-8")


def new_api_engine(d: dict, taken) -> dict:
    """Validate what the "+" form sent. Raises ValueError with a message for the user."""
    label, url, model, key = (str(d.get(k) or "").strip() for k in ("label", "url", "model", "key"))
    eid = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:24].strip("-")
    if not eid:
        raise ValueError("Give it a name")
    if eid in taken:
        raise ValueError("An engine with that name already exists")
    u = urllib.parse.urlsplit(url)
    local = u.hostname in ("127.0.0.1", "localhost", "::1")
    if not u.hostname or not (u.scheme == "https" or (u.scheme == "http" and local)):
        raise ValueError("The address must start with https:// (http:// only for a model on this PC)")
    if not model:
        raise ValueError("Enter the model name the provider uses")
    return {"id": eid, "label": label[:30], "url": url[:500], "model": model[:200], "key": key[:500]}


PROBE_LIMIT = 60      # longer lists are big paid catalogs: testing each would cost money and hit rate limits


def probe_model(url: str, key: str, model: str) -> int | None:
    """One token from one model. Returns 404 (never available), 0 (broken for now) or None (keep it)."""
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
    req = urllib.request.Request(url, headers=headers, data=json.dumps(
        {"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}]}).encode())
    try:
        with _OPENER.open(req, timeout=25):
            return None
    except urllib.error.HTTPError as e:
        dead = explain_http(e.code, e.read(2000).decode("utf-8", "replace"), model)[1]
        return (404 if e.code == 404 else 0) if dead else None
    except OSError:
        return None          # slow or unreachable is "busy", not dead


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):     # a redirect would carry the API key to another address
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def provider_models(url: str, key: str) -> list[str]:
    """The model names an OpenAI-compatible provider offers. Empty if it won't say."""
    u = urllib.parse.urlsplit(url)
    local = u.hostname in ("127.0.0.1", "localhost", "::1")
    if not url.endswith("/chat/completions") or not (u.scheme == "https" or (u.scheme == "http" and local)):
        return []
    req = urllib.request.Request(url[: -len("/chat/completions")] + "/models",
                                 headers={"Authorization": f"Bearer {key}"} if key else {})
    try:
        with _OPENER.open(req, timeout=15) as resp:
            return sorted(str(m["id"]) for m in json.loads(resp.read(2_000_000))["data"])[:1000]
    except (OSError, ValueError, KeyError, TypeError):
        return []


# listed by providers next to the chat models, but they can't hold a conversation
NOT_CHAT_RE = re.compile(r"embed|rerank|moderation|whisper|transcribe|tts|dall-e|guard|detector|clip|decider|"
                         r"decision|topic-control|reward|starcoder", re.I)
BUSY = "The model didn't answer in time. Popular ones get swamped: try again, or pick another."


def explain_http(code: int, body: str, model: str) -> tuple[str, bool]:
    """(message for the user, whether this model should be marked unavailable)"""
    try:
        data = json.loads(body)
        detail = str(data.get("detail") or (data.get("error") or {}).get("message") or data.get("title") or body)
    except (ValueError, AttributeError):
        detail = body.strip()
    if code == 404:
        return f"'{model}' is listed but not available: it isn't a chat model, or your account can't use it. Pick another.", True
    if code == 410 or "DEGRADED" in detail:
        return f"'{model}' is broken or retired on the provider's side right now. Pick another.", True
    if code in (401, 403):
        return f"The provider refused the API key ({code}). {detail[:200]}", False
    if code in (429, 502, 503, 504):
        return f"{BUSY} ({code})", False
    return f"{code} from the provider: {detail[:300]}", False


def check_model(model: str, offered: list[str]):
    """Stop a typo here instead of as a bare 404 on the first message."""
    if not offered or model in offered or f"models/{model}" in offered:     # Gemini lists "models/<name>"
        return
    near = [m for m in offered if model.lower() in m.lower()][:3]
    hint = f" Did you mean: {', '.join(near)}?" if near else " Pick one from the Model list."
    raise ValueError(f"This provider has no model called '{model}'.{hint}")


class CustomChat(AgyChat):
    """Any other agent. "command": the message goes in on stdin (or replaces {prompt}) and stdout is the reply.
    "url": an OpenAI-compatible chat completions endpoint. No tool feed, popups or usage gauge: text in, text out."""

    def __init__(self, spec: dict):
        super().__init__()
        self.spec, self.label, self.eid = spec, spec["label"], spec["id"]
        self.model = spec.get("model") if spec.get("url") else None
        self.models: list[str] = []                   # what the provider offers, for the model menu
        self.broken: set[str] = set(spec.get("hidden") or [])   # unavailable ones, left out of the menu
        self.history: list[tuple[str, str]] = []      # (role, text): these agents don't remember on their own
        self._cancel = threading.Event()

    def set_status(self, st: str, detail: str = ""):
        self.status, self.detail = st, detail
        if ENGINE["active"] == self.eid:
            hub.snapshot("chat", {"status": st, "detail": detail, "turns": self.turns, "engine": self.eid})

    async def stop(self):
        self._cancel.set()
        if self.proc is not None and self.proc.returncode is None and os.name == "nt":
            # npm and .cmd shims start the real agent as a child: take the whole tree
            await asyncio.to_thread(subprocess.run, ["taskkill", "/T", "/F", "/PID", str(self.proc.pid)],
                                    capture_output=True, creationflags=0x08000000)
        await super().stop()

    async def reset(self):
        await self.stop()
        self.history, self.turns = [], 0
        hub.entry({"id": hub.new_id("s"), "ch": "sys", "who": "sys", "text": f"New {self.label} session", "ts": time.time()})
        self.set_status("ready")

    async def pull_usage(self) -> list[dict]:
        return []

    async def load_models(self):
        if not self.spec.get("url"):
            return
        key = self.spec.get("key") or os.environ.get(str(self.spec.get("key_env") or ""), "")
        offered = await asyncio.to_thread(provider_models, self.spec["url"], key)
        self.models = [m for m in offered if not NOT_CHAT_RE.search(m)]
        push_engine()
        if not self.spec.get("checked"):
            await self.check_models(key)

    async def check_models(self, key: str):
        """Once per engine added with "+": try every listed model so the menu only holds ones that answer."""
        saved = stored_engines()
        local = urllib.parse.urlsplit(self.spec["url"]).hostname in ("127.0.0.1", "localhost", "::1")
        if local or not 0 < len(self.models) <= PROBE_LIMIT or not any(s.get("id") == self.eid for s in saved):
            return            # a local server would have to load every model; config engines are left alone
        gate, gone = asyncio.Semaphore(4), set()

        async def one(model: str):
            async with gate:
                result = await asyncio.to_thread(probe_model, self.spec["url"], key, model)
            if result is None:
                return
            self.broken.add(model)
            if result == 404:
                gone.add(model)
            push_engine()

        hub.entry({"id": hub.new_id("s"), "ch": "sys", "who": "sys", "ts": time.time(),
                   "text": f"{self.label}: checking which of {len(self.models)} models answer\u2026"})
        await asyncio.gather(*(one(m) for m in self.models))
        save_engines([{**s, "checked": True, "hidden": sorted(set(s.get("hidden") or []) | gone)}
                      if s.get("id") == self.eid else s for s in stored_engines()])
        working = [m for m in self.models if m not in self.broken]
        if self.model in self.broken and working:
            self.pick_model(working[0])
        hub.entry({"id": hub.new_id("s"), "ch": "sys", "who": "sys", "ts": time.time(),
                   "text": f"{self.label}: {len(working)} of {len(self.models)} models are usable."})
        push_engine()

    def pick_model(self, model: str) -> bool:
        if model not in self.models:
            return False
        if model != self.model and self.history:      # or the new model copies the old one's "I am ..."
            self.history, self.turns = [], 0
            hub.entry({"id": hub.new_id("s"), "ch": "sys", "who": "sys",
                       "text": f"New {self.label} session with {model}", "ts": time.time()})
        self.model = self.spec["model"] = model
        saved = stored_engines()
        if any(s.get("id") == self.eid for s in saved):          # remembered across restarts
            save_engines([{**s, "model": model} if s.get("id") == self.eid else s for s in saved])
        return True

    def _recent(self) -> list[tuple[str, str]]:
        if self.spec.get("history") is False:
            return []
        keep, size = [], 0
        for role, text in reversed(self.history):
            size += len(text)
            if size > HISTORY_CHARS:
                break
            keep.append((role, text))
        return keep[::-1]

    def _say(self, aid: str, piece: str, parts: list):
        if not piece:
            return
        if not parts:
            hub.entry({"id": aid, "ch": "chat", "who": "agent", "engine": self.eid,
                       "label": f"{self.label} · {self.model}" if self.model else self.label,
                       "text": "", "ts": time.time()})
        parts.append(piece)
        hub.delta(aid, piece)

    async def _turn(self, text: str, hidden: bool, images=None, thumbs=None):
        self.set_status("busy")
        self._cancel = threading.Event()
        if not hidden:
            e = {"id": hub.new_id("c"), "ch": "chat", "who": "you", "text": text, "ts": time.time()}
            if thumbs:
                e["imgs"] = thumbs
            hub.entry(e)
        text = text or "Look at the attached image(s)."
        aid, parts = hub.new_id("c"), []
        if self.spec.get("url"):
            await self._run_url(text, images, aid, parts)
        else:
            if images:
                paths = await asyncio.to_thread(self._save_images, images)
                text = f"[Attached image(s) saved locally: {', '.join(paths)}]\n\n{text}"
            await self._run_command(text, aid, parts)
        if not parts:
            raise RuntimeError("the agent returned nothing")
        self.history += [("user", text), ("assistant", "".join(parts).strip())]
        self.turns += 1
        self.set_status("ready")

    async def _run_command(self, text: str, aid: str, parts: list):
        context = str(self.spec.get("system") or CUSTOM_CONTEXT)
        past = "".join(f"{'User' if r == 'user' else 'Assistant'}: {t}\n\n" for r, t in self._recent())
        if past:
            prompt = f"[Context: {context}]\n\nConversation so far:\n{past}User: {text}"
        else:
            prompt = text if self.turns else f"[Context: {context}]\n\n{text}"
        argv = list(self.spec["command"])
        exe = shutil.which(argv[0])
        if not exe:
            raise RuntimeError(f"can't find '{argv[0]}' on this computer")
        argv[0] = exe
        in_args = any("{prompt}" in a for a in argv[1:])
        if in_args:
            if exe.lower().endswith((".cmd", ".bat")):     # cmd.exe would run shell characters in the message
                raise RuntimeError(f"'{Path(exe).name}' is a batch file: remove {{prompt}} and let the message go in on stdin")
            argv = [argv[0]] + [a.replace("{prompt}", prompt) for a in argv[1:]]
        self.proc = proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(AGENT), env={**os.environ, "NO_COLOR": "1", "TERM": "dumb"},
            stdin=subprocess.DEVNULL if in_args else subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=0x08000000 if os.name == "nt" else 0)

        async def feed():
            if proc.stdin is not None:
                try:
                    proc.stdin.write(prompt.encode("utf-8"))
                    await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                proc.stdin.close()

        feeder, errors = asyncio.create_task(feed()), asyncio.create_task(proc.stderr.read())
        decode = codecs.getincrementaldecoder("utf-8")("replace").decode
        try:
            while raw := await proc.stdout.read(512):
                self._say(aid, _ANSI_RE.sub("", decode(raw)), parts)
            await proc.wait()
            if proc.returncode and not self._cancel.is_set():
                err = _ANSI_RE.sub("", (await errors).decode("utf-8", "replace")).strip()
                raise RuntimeError(err[-200:] or f"exited with code {proc.returncode}")
        finally:
            feeder.cancel()
            errors.cancel()
            self.proc = None

    async def _run_url(self, text: str, images, aid: str, parts: list):
        content = text if not images else [{"type": "text", "text": text}] + [
            {"type": "image_url", "image_url": {"url": f"data:{m};base64,{b}"}} for m, b in images]
        system = str(self.spec.get("system") or CUSTOM_CONTEXT)
        messages = [{"role": "system", "content": system}]
        messages += [{"role": r, "content": t} for r, t in self._recent()]
        messages.append({"role": "user", "content": content})
        headers = {"Content-Type": "application/json"}
        if self.spec.get("key"):                      # added from the page; lives in ENGINE_STORE
            headers["Authorization"] = f"Bearer {self.spec['key']}"
        elif self.spec.get("key_env"):
            key = os.environ.get(str(self.spec["key_env"]))
            if not key:
                raise RuntimeError(f"environment variable {self.spec['key_env']} is not set")
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(self.spec["url"], headers=headers, data=json.dumps(
            {"model": self.model or "", "messages": messages, "stream": True}).encode())
        loop, cancel = asyncio.get_running_loop(), self._cancel

        def pull():
            try:
                resp = _OPENER.open(req, timeout=120)
            except urllib.error.HTTPError as e:
                why, dead = explain_http(e.code, e.read(2000).decode("utf-8", "replace"), self.model)
                if dead:
                    self.broken.add(self.model)
                    if e.code == 404:                  # not coming back, unlike a temporary outage: remember it
                        save_engines([{**s, "hidden": sorted(set(s.get("hidden") or []) | {self.model})}
                                      if s.get("id") == self.eid else s for s in stored_engines()])
                    loop.call_soon_threadsafe(push_engine)
                if e.code == 504 and images and "api.nvidia.com" in self.spec["url"]:
                    why = "NVIDIA timed out. NIM often does this with screenshots and images: send text only. (504)"
                raise RuntimeError(why) from None
            except (TimeoutError, urllib.error.URLError) as e:
                if isinstance(e, TimeoutError) or isinstance(e.reason, TimeoutError):
                    raise RuntimeError(BUSY) from None
                raise RuntimeError(f"couldn't reach {self.spec['url']}: {e.reason}") from None
            with resp:
                got, deadline = 0, time.time() + 900
                while True:
                    line = resp.readline(1_000_000)
                    if not line or cancel.is_set():
                        return
                    got += len(line)
                    if got > 8_000_000 or time.time() > deadline:
                        raise RuntimeError("the reply was too long, so it was cut off")
                    line = line.decode("utf-8", "replace").strip()
                    if not line.startswith("data:") or line.endswith("[DONE]"):
                        continue
                    try:
                        piece = json.loads(line[5:])["choices"][0]["delta"].get("content")
                    except (ValueError, KeyError, IndexError, AttributeError, TypeError):
                        continue
                    if piece:
                        loop.call_soon_threadsafe(self._say, aid, piece, parts)

        await asyncio.to_thread(pull)
        await asyncio.sleep(0)                        # let the last queued pieces land


CUSTOM_ENGINES = engine_specs(list(CFG.get("engines") or []) + stored_engines())


def all_engines() -> tuple[str, ...]:
    return tuple(enabled_builtins()) + tuple(e["id"] for e in CUSTOM_ENGINES)


class NoChat:
    """Stands in while no agent has been added."""
    status, detail, turns = "off", "", 0

    async def send(self, *a, **kw):
        hub.entry({"id": hub.new_id("s"), "ch": "sys", "who": "sys", "ts": time.time(),
                   "text": "No agent yet. Press + / \u2212 at the top to add one."})

    async def stop(self):
        pass

    async def reset(self):
        pass

    async def pull_usage(self):
        return []

    def answer(self, qid, answers):
        return "no open question"


no_chat = NoChat()
ENGINES = all_engines()
ENGINE = {"active": CFG.get("default_engine") if CFG.get("default_engine") in ENGINES else (ENGINES or ("none",))[0]}
chat = Chat()
agy_chat = AgyChat()
custom_chats = {e["id"]: CustomChat(e) for e in CUSTOM_ENGINES}


def active_chat():
    eng = ENGINE["active"]
    return custom_chats.get(eng) or {"claude": chat, "antigravity": agy_chat}.get(eng, no_chat)


def push_engine():
    c = active_chat()
    hub.snapshot("engine", {"active": ENGINE["active"], "agy_model": agy_chat.model or "", "agy_models": AGY_MODELS,
                            "claude_model": chat.model or "", "claude_models": CLAUDE_MODELS,
                            "builtins": enabled_builtins(), "assistant": str(CFG.get("assistant_name") or "Claude"),
                            "custom": [{"id": e["id"], "label": e["label"],   # never the key
                                        "nim": "api.nvidia.com" in str(e.get("url") or ""),
                                        "removable": e["id"] in {s.get("id") for s in stored_engines()},
                                        "model": custom_chats[e["id"]].model or "", "models": custom_chats[e["id"]].models,
                                        "broken": sorted(custom_chats[e["id"]].broken)}
                                       for e in CUSTOM_ENGINES]})
    hub.snapshot("chat", {"status": c.status, "detail": c.detail, "turns": c.turns, "engine": ENGINE["active"]})


async def vitals_loop():
    while True:
        try:
            hub.snapshot("vitals", await asyncio.to_thread(compute_vitals))
        except Exception as e:
            log(f"[vitals] {e!r}")
        seen = skills_stamp()
        for _ in range(10):                      # every 30 s, or right away when a skill is added or removed
            await asyncio.sleep(3)
            if skills_stamp() != seen:
                break


def skills_stamp() -> float:
    try:
        return (AGENT / ".claude" / "skills").stat().st_mtime
    except OSError:
        return 0.0


async def sys_loop():
    while True:
        hub.snapshot("sys", mem_info())
        await asyncio.sleep(5)


# ───────────────────────────── HTTP ─────────────────────────────
def guard(request) -> JSONResponse | None:
    if request.headers.get("host", "") not in HOSTS:
        return JSONResponse({"error": "bad host"}, status_code=403)
    origin = request.headers.get("origin")
    if origin and origin not in ORIGINS:
        return JSONResponse({"error": "bad origin"}, status_code=403)
    tok = request.headers.get("x-jos-token") or request.query_params.get("token") or ""
    if not secrets.compare_digest(tok.encode("utf-8"), TOKEN.encode("utf-8")):   # bytes: str compare raises TypeError on non-ASCII
        return JSONResponse({"error": "bad token"}, status_code=403)
    return None


def local_secret() -> bytes:
    """Per-user secret the command center, the engine and the desktop launcher use to recognise each other, so
    something else that grabbed a port first is not mistaken for them."""
    path = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "MBLCommandCenter" / "local-secret.txt"
    for _ in range(3):
        try:
            tok = path.read_text(encoding="utf-8").strip()
            if len(tok) >= 32:
                return tok.encode("utf-8")
        except OSError:
            pass
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
                f.write(secrets.token_urlsafe(32))
        except FileExistsError:
            time.sleep(0.05)
        except OSError:
            break
    raise OSError(f"cannot read or create {path}")


def identity_mac(role: str, nonce: str) -> str:
    return hmac.new(local_secret(), f"{role}:{nonce}".encode("utf-8"), hashlib.sha256).hexdigest()


async def api_identify(request):
    return JSONResponse({"mac": identity_mac("engine", request.query_params.get("n", "")[:64])})


async def index(request):
    if request.headers.get("host", "") not in HOSTS:
        return HTMLResponse("forbidden", status_code=403)
    # The page carries the token that drives the agent, so it goes only to the owner: through the signed-in command
    # center (which proves itself), or a browser that opened the sign-in link printed at start.
    login, cookie = identity_mac("engine", "login"), f"cchq_engine_{PORT}"
    given = request.query_params.get("t", "")
    if given and secrets.compare_digest(given.encode("utf-8"), login.encode("utf-8")):
        resp = HTMLResponse('<!doctype html><meta http-equiv="refresh" content="0;url=/"><a href="/">Open</a>',
                            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        resp.set_cookie(cookie, login, max_age=31536000, httponly=True, samesite="strict")
        return resp
    if not (secrets.compare_digest(request.headers.get("x-cchq-proof", "").encode("utf-8"),
                                   identity_mac("proxy", "page").encode("utf-8"))
            or secrets.compare_digest(request.cookies.get(cookie, "").encode("utf-8"), login.encode("utf-8"))):
        return HTMLResponse("Open this through the Command Center, or use the sign-in link printed by the engine.", status_code=401)
    # Behind the command center the page lives under a prefix (X-Forwarded-Prefix: /core); standalone it is "".
    prefix = request.headers.get("x-forwarded-prefix", "")
    prefix = prefix if re.fullmatch(r"/[A-Za-z0-9_-]{1,32}", prefix) else ""
    html = ((HERE / "static" / "index.html").read_text(encoding="utf-8")
            .replace("__JOS_TOKEN__", TOKEN).replace("__V__", asset_version()).replace("__JOS_BASE__", prefix))
    return HTMLResponse(html, headers={"Cache-Control": "no-store", "X-Frame-Options": "SAMEORIGIN",
                                       "Content-Security-Policy": "frame-ancestors 'self'"})


async def events(request):
    bad = guard(request)
    if bad:
        return bad
    q: asyncio.Queue = asyncio.Queue(2000)
    hub.subs.add(q)

    async def gen():
        try:
            yield {"event": "hello", "data": json.dumps({"name": VOICE_NAME.upper(),
                                                         "ptt": str(BT_CFG.get("ptt_key", "home"))})}
            for e in list(hub.entries.values()):
                yield {"event": "entry", "data": json.dumps(e)}
            for k, v in list(hub.snap.items()):
                yield {"event": k, "data": json.dumps(v)}
            while True:
                try:
                    yield await asyncio.wait_for(q.get(), 15)
                except asyncio.TimeoutError:
                    yield {"event": "ping", "data": "1"}
        finally:
            hub.subs.discard(q)

    return EventSourceResponse(gen())


async def _json(request) -> dict:
    try:
        d = await request.json()
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _text(d: dict, limit: int = 8000) -> str:
    return str(d.get("text") or "").strip()[:limit]


def _fmt_reset(ts: int | None) -> str:
    if not ts or ts <= 0:
        return "—"
    delta = int(ts - time.time())
    local = dt.datetime.fromtimestamp(ts)
    when = local.strftime("%H:%M") if local.date() == dt.date.today() else local.strftime("%b %d %H:%M")
    if delta <= 0:
        return f"now ({when})"
    days, rem = divmod(delta, 86400)
    hrs, rem = divmod(rem, 3600)
    mins = rem // 60
    if days:
        rel = f"{days}d {hrs}h"
    elif hrs:
        rel = f"{hrs}h {mins}m"
    else:
        rel = f"{max(1, mins)}m"
    return f"in {rel} ({when})"


async def handle_usage_cmd():
    eng = ENGINE["active"]
    if eng in custom_chats:
        c = custom_chats[eng]
        lines = [f"#### {c.label}", f"**Turns:** {c.turns}. This engine reports no usage numbers."]
    elif eng == "antigravity":
        rows = await agy_chat.pull_usage()
        cur = agy_chat.model or ""
        mlabel = next((m["label"] for m in AGY_MODELS if m["id"] == cur), cur or "Default (CLI)")
        lines = [f"#### Antigravity Usage", f"**Model:** `{mlabel}` · **Turns:** {agy_chat.turns}"]
        if rows:
            lines.append("| **Pool** | **Window** | **Used** | **Remaining** | **Resets** |")
            for r in rows:
                win = re.sub(r"\s*Limit Remaining$", "", r["window"], flags=re.I)
                lines.append(f"| {r['group']} | {win} | {round(r['used'])}% | {round(r['remaining'])}% | {_fmt_reset(r['resets'])} |")
        else:
            lines.append("Could not fetch usage from `agy usage`.")
    else:
        data = await chat.pull_usage()
        cur = chat.model or ""
        mlabel = next((m["label"] for m in CLAUDE_MODELS if m["id"] == cur), cur or "Default (settings)")
        lines = [f"#### Claude Code Usage", f"**Model:** `{mlabel}` · **Turns:** {chat.turns}"]
        if data:
            lines.append("| **Window** | **Used** | **Remaining** | **Resets** |")
            for key, label in (("five_hour", "5-Hour"), ("seven_day", "7-Day")):
                w = data.get(key)
                if not w or w.get("pct") is None:
                    continue
                used = round(float(w["pct"]))
                lines.append(f"| {label} | {used}% | {max(0, 100 - used)}% | {_fmt_reset(w.get('resets'))} |")
        else:
            lines.append("Could not fetch Claude usage (session not connected or `get_usage` unavailable).")
    hub.entry({"id": hub.new_id("c"), "ch": "chat", "who": "agent", "engine": eng, "text": "\n".join(lines), "ts": time.time()})


async def api_chat(request):
    bad = guard(request)
    if bad:
        return bad
    d = await _json(request)
    t = _text(d)
    images, thumbs = [], []
    for im in (d.get("images") or [])[:6]:
        if not isinstance(im, dict) or im.get("media_type") not in IMG_TYPES:
            return JSONResponse({"error": "bad image"}, status_code=400)
        data = str(im.get("data") or "")
        if not data or len(data) > 7_000_000 or not re.fullmatch(r"[A-Za-z0-9+/=]+", data):
            return JSONResponse({"error": "bad image data (too big or not base64)"}, status_code=400)
        images.append((im["media_type"], data))
    for th in (d.get("thumbs") or [])[:6]:
        if isinstance(th, str) and len(th) < 120_000 and THUMB_RE.match(th):
            thumbs.append(th)
    if not t and not images:
        return JSONResponse({"error": "empty"}, status_code=400)
    if not images and t.lower() == "/usage":
        hub.entry({"id": hub.new_id("c"), "ch": "chat", "who": "you", "text": t, "ts": time.time()})
        asyncio.create_task(handle_usage_cmd())
        return JSONResponse({"ok": True})
    await active_chat().send(t, images=images or None, thumbs=thumbs or None)
    return JSONResponse({"ok": True})


async def api_ask(request):
    bad = guard(request)
    if bad:
        return bad
    d = await _json(request)
    r = active_chat().answer(str(d.get("id") or ""), None if d.get("dismiss") else d.get("answers"))
    return JSONResponse({"ok": r == "ok", "result": r}, status_code=200 if r == "ok" else 409)


async def api_chat_stop(request):
    bad = guard(request)
    if bad:
        return bad
    await active_chat().stop()
    return JSONResponse({"ok": True})


async def api_chat_reset(request):
    bad = guard(request)
    if bad:
        return bad
    asyncio.create_task(active_chat().reset())
    return JSONResponse({"ok": True})


async def api_transcript_clear(request):
    """Wipe the on-screen transcript only. The chat session and its context are untouched."""
    bad = guard(request)
    if bad:
        return bad
    hub.entries.clear()
    hub.emit("clear", {})
    return JSONResponse({"ok": True})


async def api_engine(request):
    bad = guard(request)
    if bad:
        return bad
    d = await _json(request)
    eng = str(d.get("engine") or "").strip().lower()
    if eng not in ENGINES:
        return JSONResponse({"error": f"engine must be one of: {', '.join(ENGINES)}"}, status_code=400)
    if "model" in d and eng == "antigravity":
        m = str(d.get("model") or "").strip()
        agy_chat.model = m or None
    if "claude_model" in d:
        cm = str(d.get("claude_model") or "").strip()
        if cm not in {m["id"] for m in CLAUDE_MODELS}:
            return JSONResponse({"error": "unknown Claude model"}, status_code=400)
        if chat.status == "busy":
            return JSONResponse({"error": "Claude is mid-reply; wait for it or hit Stop, then switch"}, status_code=409)
        r = await chat.set_model(cm or None)
        if r != "ok":
            return JSONResponse({"error": r}, status_code=500)
    if "custom_model" in d and eng in custom_chats:
        if not custom_chats[eng].pick_model(str(d.get("custom_model") or "")):
            return JSONResponse({"error": "the provider doesn't offer that model"}, status_code=400)
    changed = ENGINE["active"] != eng
    ENGINE["active"] = eng
    push_engine()
    if changed:
        label = custom_chats[eng].label if eng in custom_chats else {"antigravity": "Antigravity (Gemini 4)"}.get(eng, "Claude Code")
        hub.entry({"id": hub.new_id("s"), "ch": "sys", "who": "sys", "text": f"Switched engine to {label}", "ts": time.time()})
    asyncio.create_task(active_chat().pull_usage())
    return JSONResponse({"ok": True, "engine": ENGINE["active"], "agy_model": agy_chat.model, "claude_model": chat.model or ""})


async def api_engines(request):
    """Add or remove an API engine. The command center refuses this route for phone / remote connections."""
    global ENGINES
    bad = guard(request)
    if bad:
        return bad
    d = await _json(request)
    saved = stored_engines()
    if d.get("action") in ("add", "remove") and d.get("builtin"):
        eid = str(d.get("builtin"))
        if eid not in BUILTINS:
            return JSONResponse({"error": "unknown agent"}, status_code=400)
        if d["action"] == "add" and eid == "antigravity" and not shutil.which("agy"):
            return JSONResponse({"error": AGY_MISSING}, status_code=400)
        set_builtin(eid, d["action"] == "add")
        if d["action"] == "remove":
            await {"claude": chat, "antigravity": agy_chat}[eid].stop()
    elif d.get("action") == "add":
        try:
            spec = new_api_engine(d, ENGINES)
            check_model(spec["model"], await asyncio.to_thread(provider_models, spec["url"], spec["key"]))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        save_engines(saved + [spec])
        CUSTOM_ENGINES.append(spec)
        custom_chats[spec["id"]] = CustomChat(spec)
        custom_chats[spec["id"]].begin()
        asyncio.create_task(custom_chats[spec["id"]].load_models())
    elif d.get("action") == "models":
        offered = await asyncio.to_thread(provider_models, str(d.get("url") or ""), str(d.get("key") or "").strip())
        return JSONResponse({"ok": True, "models": offered})
    elif d.get("action") == "remove":
        eid = str(d.get("id") or "")
        if eid not in {s.get("id") for s in saved} or eid not in custom_chats:
            return JSONResponse({"error": "only engines added here can be removed"}, status_code=400)
        save_engines([s for s in saved if s.get("id") != eid])
        gone = custom_chats.pop(eid)
        await gone.close()
        gone.worker.cancel()
        CUSTOM_ENGINES[:] = [e for e in CUSTOM_ENGINES if e["id"] != eid]
    else:
        return JSONResponse({"error": "unknown action"}, status_code=400)
    ENGINES = all_engines()
    if ENGINE["active"] not in ENGINES:
        ENGINE["active"] = (ENGINES or ("none",))[0]
    push_engine()
    return JSONResponse({"ok": True})


def voice_engine(wanted: str) -> str:
    """Voice only ever runs on an agent the user added. "" when they have added neither."""
    added = enabled_builtins()
    return wanted if wanted in added else (added[0] if added else "")


async def api_voice(request):
    bad = guard(request)
    if bad:
        return bad
    action = request.path_params["action"]
    if action == "start":
        d = await _json(request)
        eng = str(d.get("engine") or voice.engine).strip().lower()
        if eng not in ("claude", "antigravity"):
            eng = voice.engine
        eng = voice_engine(eng)
        if not eng:
            return JSONResponse({"error": "Add Claude or Antigravity with + / - first: the voice line runs on one of them."},
                                status_code=400)
        mdl = agy_chat.model if eng == "antigravity" else None
        r = await asyncio.to_thread(voice.start, eng, mdl)
    elif action == "engine":
        d = await _json(request)
        eng = str(d.get("engine") or "").strip().lower()
        if eng not in ("claude", "antigravity"):
            return JSONResponse({"error": "engine must be claude or antigravity"}, status_code=400)
        voice.engine = eng
        r = "ok"
    elif action == "stop":
        r = voice.stop()
    elif action == "say":
        t = _text(await _json(request), 2000)
        r = voice.say(t) if t else "empty"
    else:
        return JSONResponse({"error": "unknown"}, status_code=404)
    hub.snapshot("voice", voice.status())
    return JSONResponse({"ok": r == "ok", "result": r})


async def api_skill(request):
    bad = guard(request)
    if bad:
        return bad
    name = str((await _json(request)).get("name") or "")
    if name not in {s["name"] for s in list_skills()["project"]}:
        return JSONResponse({"error": "unknown skill"}, status_code=404)
    await active_chat().send(f"Use the {name} skill. Tell me what you need from me before you start, or what you can already see is next.")
    return JSONResponse({"ok": True})


async def api_ping(request):
    return JSONResponse({"ok": True, "app": "cchq"})


@asynccontextmanager
async def lifespan(app):
    chat.begin()
    agy_chat.begin()
    push_engine()
    for c in custom_chats.values():
        c.begin()
        asyncio.create_task(c.load_models())
    asyncio.create_task(load_agy_models())
    tasks = [asyncio.create_task(f()) for f in (bus_loop, log_loop, vitals_loop, sys_loop, voice_loop)]
    if CFG["chat_autostart"] and ENGINE["active"] == "claude" and "claude" in ENGINES and not os.environ.get("JOS_NO_AUTOSTART"):
        asyncio.create_task(chat.start(warm=True))
    log(f"[cchq] up on http://127.0.0.1:{PORT}/")
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        voice.kill()
        await chat.close()
        await agy_chat.close()
        for c in custom_chats.values():
            await c.close()


app = Starlette(
    routes=[
        Route("/", index),
        Route("/api/ping", api_ping),
        Route("/api/events", events),
        Route("/api/chat", api_chat, methods=["POST"]),
        Route("/api/chat/stop", api_chat_stop, methods=["POST"]),
        Route("/api/ask", api_ask, methods=["POST"]),
        Route("/api/chat/reset", api_chat_reset, methods=["POST"]),
        Route("/api/transcript/clear", api_transcript_clear, methods=["POST"]),
        Route("/api/engine", api_engine, methods=["POST"]),
        Route("/api/engines", api_engines, methods=["POST"]),
        Route("/api/voice/{action}", api_voice, methods=["POST"]),
        Route("/api/skill", api_skill, methods=["POST"]),
        Route("/api/identify", api_identify),
        Mount("/static", FreshStatic(directory=str(HERE / "static")), name="static"),
    ],
    lifespan=lifespan,
    # every route, the static files included, answers only to this PC's own names (no DNS rebinding)
    middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=sorted({h.rsplit(":", 1)[0] for h in HOSTS}))],
)

if __name__ == "__main__":
    try:
        print(f"Using it without the command center? Sign in once: http://127.0.0.1:{PORT}/?t={identity_mac('engine', 'login')}", flush=True)
    except OSError:
        pass
    try:
        uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
    except SystemExit:
        raise
    except KeyboardInterrupt:
        pass
