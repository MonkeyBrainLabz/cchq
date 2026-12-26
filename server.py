"""Monkey Brain Labz — Command Center OS (v1 Local-First Server).

Pure Python 3 stdlib backend. Zero external dependencies required.
Security defaults:
  - Binds strictly to 127.0.0.1 by default (use --host only when intentionally
    exposing over a private Tailscale interface).
  - Validates Host header strictly (loopback literals; Tailscale 100.64.0.0/10
    IP literals only when explicitly bound off-loopback).
  - Enforces CSRF protection on all POST endpoints (Origin check, strict
    Content-Type: application/json, and per-launch X-MBL-Token header).
  - Requires X-MBL-Token on all /api/* requests when bound off-loopback.
  - All PC cleanup scans are strictly read-only.
  - Peer review workflow is explicit command/button triggered only (never auto-runs).

Signed: (agy)
"""
from __future__ import annotations

import argparse
import base64
import codecs
import datetime as dt
import http.client
import importlib.util
import hashlib
import hmac
import ipaddress
import json
import math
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
from collections import OrderedDict
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
import urllib.request
from urllib.parse import parse_qs, quote, unquote, urlparse, urlsplit

if getattr(sys, "frozen", False):
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    # Keep config & user data cleanly in the project folder even when the .exe sits on Desktop
    _default_home = Path.home() / "mbl-command-center"
    ROOT = _default_home if _default_home.exists() else Path(sys.executable).resolve().parent
    STATIC_DIR = BUNDLE_DIR / "static"
else:
    ROOT = Path(__file__).resolve().parent
    STATIC_DIR = ROOT / "static"

CONFIG_FILE = ROOT / "config.json"
EXAMPLE_CONFIG_FILE = (BUNDLE_DIR if getattr(sys, "frozen", False) else ROOT) / "config.example.json"

CONFIG_LOCK = threading.Lock()
CAPTURE_LOCK = threading.Lock()

TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
SESSION_TOKEN = os.environ.get("MBL_AUTH_TOKEN") or secrets.token_urlsafe(32)
COOKIE_NAME = "mbl_session"
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")


def token_path() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "MBLCommandCenter" / "token.txt"


def load_or_create_persistent_token() -> str:
    """Stable token for phone mode, stored outside the repo so the phone's cookie survives restarts."""
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "MBLCommandCenter"
    f = base / "token.txt"
    try:
        tok = f.read_text(encoding="utf-8").strip()
        if len(tok) >= 32:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(32)
    _atomic_write_text(f, tok + "\n")
    return tok


def _atomic_write_text(target: Path, text: str, keep_backup: bool = False) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if keep_backup and target.exists():
        try:
            shutil.copy2(target, target.with_suffix(target.suffix + ".bak"))
        except OSError:
            pass
    tmp = target.with_suffix(target.suffix + f".tmp.{secrets.token_hex(4)}")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, target)


def _sanitize_meta(val: object, default: str) -> str:
    s = re.sub(r"[\r\n:]+", " ", str(val or "")).strip()
    s = re.sub(r"[^A-Za-z0-9 _().-]+", "", s).strip()
    return s[:80] or default


def _collapse_line(val: object) -> str:
    return re.sub(r"[\r\n]+", " ", str(val or "")).strip()


def _safe_float(val: str) -> float | None:
    try:
        return float(val.strip())
    except (ValueError, AttributeError):
        return None


def _is_loopback_bind(host: str) -> bool:
    return (host or "").strip().lower() in LOOPBACK_HOSTS


def load_config() -> dict:
    with CONFIG_LOCK:
        src = CONFIG_FILE if CONFIG_FILE.exists() else EXAMPLE_CONFIG_FILE
        data = json.loads(src.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Config file must contain a JSON object")
        paths = data.get("paths")
        if isinstance(paths, dict):
            for k, v in paths.items():
                if isinstance(v, str) and v.startswith("./"):
                    paths[k] = str(ROOT / v[2:])
        return data


def validate_and_save_config(incoming: dict) -> dict:
    if not isinstance(incoming, dict) or not incoming:
        raise ValueError("Config payload must be a non-empty JSON object")

    with CONFIG_LOCK:
        src = CONFIG_FILE if CONFIG_FILE.exists() else EXAMPLE_CONFIG_FILE
        existing = json.loads(src.read_text(encoding="utf-8")) if src.exists() else {}
        if not isinstance(existing, dict):
            existing = {}

        # Validate required UI sections
        brand = incoming.get("brand")
        if not isinstance(brand, dict) or not isinstance(brand.get("name"), str) or not brand["name"].strip():
            raise ValueError("Config requires brand.name (non-empty string)")

        theme = incoming.get("theme")
        if not isinstance(theme, dict) or not isinstance(theme.get("colors"), dict):
            raise ValueError("Config requires theme.colors object")
        for k, v in theme["colors"].items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise ValueError("theme.colors must map strings to strings")
            if not COLOR_RE.match(v.strip()):
                raise ValueError(f"theme.colors.{k} must be a #hex color")

        modules = incoming.get("modules", existing.get("modules", {}))
        if not isinstance(modules, dict) or not all(isinstance(k, str) and isinstance(v, bool) for k, v in modules.items()):
            raise ValueError("modules must map strings to booleans")

        merged = dict(existing)
        merged["brand"] = {
            "name": brand["name"].strip()[:100],
            "subtitle": str(brand.get("subtitle", "")).strip()[:120],
            "logoUrl": str(brand.get("logoUrl", existing.get("brand", {}).get("logoUrl", "/assets/mbl-logo.jpg"))).strip()[:200],
        }
        # Server-owned brand fields the browser can't set
        if "captureTag" in existing.get("brand", {}):
            merged["brand"]["captureTag"] = existing["brand"]["captureTag"]
        bg_in = theme.get("background")
        bg_ex = existing.get("theme", {}).get("background", {})
        if not isinstance(bg_ex, dict):
            bg_ex = {}
        bg_out = {
            "enabled": bool(bg_ex.get("enabled", False)),
            "v": int(bg_ex.get("v", 0) or 0),
            "dim": int(bg_ex.get("dim", 55) if isinstance(bg_ex.get("dim"), (int, float)) else 55),
            "blur": int(bg_ex.get("blur", 0) if isinstance(bg_ex.get("blur"), (int, float)) else 0),
        }
        if isinstance(bg_in, dict):
            if isinstance(bg_in.get("dim"), (int, float)) and math.isfinite(bg_in["dim"]):
                bg_out["dim"] = max(0, min(95, int(round(bg_in["dim"]))))
            if isinstance(bg_in.get("blur"), (int, float)) and math.isfinite(bg_in["blur"]):
                bg_out["blur"] = max(0, min(24, int(round(bg_in["blur"]))))
        merged["theme"] = {
            "preset": str(theme.get("preset", "custom")).strip()[:40],
            "colors": {str(k): str(v).strip()[:32] for k, v in theme["colors"].items()},
            "background": bg_out,
        }
        merged["modules"] = modules
        merged["coreAutostart"] = bool(incoming.get("coreAutostart", existing.get("coreAutostart", True)))

        # Optional editable lists (validated as lists of dicts)
        for list_key in ("agents", "projects", "compute"):
            if list_key in incoming:
                if not isinstance(incoming[list_key], list) or not all(isinstance(x, dict) for x in incoming[list_key]):
                    raise ValueError(f"{list_key} must be a list of objects")
                if list_key == "compute" and not all(isinstance(x.get(k, 0), (int, float)) for x in incoming[list_key] for k in ("used", "total")):
                    raise ValueError("compute used/total must be numbers")
                merged[list_key] = incoming[list_key]
        if "skillsRadar" in incoming:
            if not isinstance(incoming["skillsRadar"], dict):
                raise ValueError("skillsRadar must be an object")
            merged["skillsRadar"] = incoming["skillsRadar"]

        # Security: paths are NEVER writable from the browser — always preserve server-side paths
        merged["paths"] = existing.get("paths", {})

        _atomic_write_text(CONFIG_FILE, json.dumps(merged, indent=2, ensure_ascii=False) + "\n", keep_backup=True)
        return merged


BG_DIR: Path | None = None
BG_MAX_BYTES = 12_000_000   # 12 MB decoded PNG/JPG cap


def _bg_dir() -> Path:
    d = BG_DIR or (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "MBLCommandCenter")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _find_bg_file() -> tuple[Path | None, str]:
    d = _bg_dir()
    for ext, mime in (("png", "image/png"), ("jpg", "image/jpeg")):
        p = d / f"custom-bg.{ext}"
        if p.exists() and p.is_file():
            return p, mime
    return None, ""


def _update_bg_config(updates: dict) -> dict:
    with CONFIG_LOCK:
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig")) if CONFIG_FILE.exists() else {}
            if not isinstance(cfg, dict):
                cfg = {}
        except Exception:
            cfg = {}
        theme = cfg.setdefault("theme", {})
        if not isinstance(theme, dict):
            theme = {}
            cfg["theme"] = theme
        bg = dict(theme.get("background") or {})
        bg.setdefault("dim", 55)
        bg.setdefault("blur", 0)
        bg.update(updates)
        theme["background"] = bg
        _atomic_write_text(CONFIG_FILE, json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", keep_backup=True)
        return bg


def save_custom_background(body: dict) -> tuple[int, dict]:
    """Validate and save/clear a custom PNG or JPG wallpaper for non-Live-Core tabs."""
    d = _bg_dir()
    if body.get("clear"):
        for ext in ("png", "jpg"):
            try:
                (d / f"custom-bg.{ext}").unlink(missing_ok=True)
            except OSError:
                pass
        bg = _update_bg_config({"enabled": False, "v": int(time.time())})
        return HTTPStatus.OK, {"ok": True, "enabled": False, "background": bg}

    data_url = str(body.get("dataUrl") or "")
    m = re.match(r"^data:image/(png|jpeg|jpg);base64,([A-Za-z0-9+/=\s]+)$", data_url)
    if not m:
        return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Only PNG or JPG images are supported."}
    kind = "png" if m.group(1) == "png" else "jpg"
    try:
        raw = base64.b64decode(m.group(2), validate=True)
    except Exception:
        return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid base64 image data."}
    if not raw or len(raw) > BG_MAX_BYTES:
        return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Image must be between 1 byte and 12 MB."}
    # Magic-byte verification: never trust the data URL header alone
    if kind == "png" and not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "File is not a valid PNG image."}
    if kind == "jpg" and not raw.startswith(b"\xff\xd8\xff"):
        return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "File is not a valid JPG image."}

    target = d / f"custom-bg.{kind}"
    other = d / f"custom-bg.{'jpg' if kind == 'png' else 'png'}"
    tmp = d / f"custom-bg.{kind}.tmp"
    tmp.write_bytes(raw)
    os.replace(tmp, target)
    try:
        other.unlink(missing_ok=True)
    except OSError:
        pass

    ver = int(time.time())
    bg = _update_bg_config({"enabled": True, "v": ver})
    return HTTPStatus.OK, {"ok": True, "enabled": True, "url": f"/api/background?v={ver}", "background": bg}


def safe_read_text(path: Path, max_chars: int = 30000) -> str:
    try:
        if path.exists() and path.is_file():
            return path.read_text(encoding="utf-8", errors="replace")[:max_chars]
    except OSError:
        pass
    return ""


_DAILY_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DAILY_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.md$")


def _index_daily_notes(cfg: dict) -> dict[str, Path]:
    """Map YYYY-MM-DD -> Path for every dated daily note under 01 - Daily Notes."""
    vault = Path(cfg.get("paths", {}).get("vaultDir", ""))
    daily_root = vault / "01 - Daily Notes"
    out: dict[str, Path] = {}
    if not daily_root.exists():
        return out
    try:
        root_res = daily_root.resolve()
    except OSError:
        return out
    for p in daily_root.rglob("*.md"):
        m = _DAILY_FILE_RE.match(p.name)
        if not m:
            continue
        try:
            rp = p.resolve()
            if not rp.is_relative_to(root_res):
                continue
        except OSError:
            continue
        out[m.group(1)] = rp
    return out


def get_daily_note_payload(cfg: dict, date_str: str) -> tuple[int, dict]:
    date_str = (date_str or "").strip()
    if not _DAILY_DATE_RE.fullmatch(date_str):
        return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid date (expected YYYY-MM-DD)"}
    idx = _index_daily_notes(cfg)
    p = idx.get(date_str)
    if not p or not p.exists():
        return HTTPStatus.OK, {
            "ok": True,
            "exists": False,
            "date": date_str,
            "name": f"{date_str}.md",
            "modified": "",
            "content": "",
        }
    return HTTPStatus.OK, {
        "ok": True,
        "exists": True,
        "date": date_str,
        "name": p.name,
        "modified": dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
        "content": safe_read_text(p, 32000),
    }


def get_priorities_payload(cfg: dict) -> dict:
    vault = Path(cfg.get("paths", {}).get("vaultDir", ""))
    priorities_md = safe_read_text(vault / "Active Priorities.md")
    index_md = safe_read_text(vault / "VAULT-INDEX.md")

    # Index all dated daily notes for calendar navigation + keep recentNotes for compatibility
    daily_idx = _index_daily_notes(cfg)
    available_dates = sorted(daily_idx.keys(), reverse=True)
    latest_date = available_dates[0] if available_dates else None
    recent_notes = []
    for d in available_dates[:5]:
        p = daily_idx[d]
        recent_notes.append({
            "date": d,
            "name": p.name,
            "path": str(p),
            "modified": dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
            "content": safe_read_text(p, 8000),
        })

    return {
        "prioritiesMd": priorities_md,
        "indexMd": index_md,
        "recentNotes": recent_notes,
        "availableDates": available_dates,
        "latestDate": latest_date,
        "vaultExists": vault.exists(),
    }


def get_leads_payload(cfg: dict) -> dict:
    leads_dir = Path(cfg.get("paths", {}).get("leadsDir", ""))
    docs = []
    if leads_dir.exists():
        for p in sorted(leads_dir.glob("*.md"))[:40]:
            if p.is_file():
                docs.append({
                    "name": p.name,
                    "modified": dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d"),
                    "content": safe_read_text(p, 20000),
                })
    return {"docs": docs, "leadsDir": str(leads_dir)}


def _parse_frontmatter(content: str) -> dict[str, str]:
    """Parse key: value pairs strictly inside the leading --- YAML frontmatter block."""
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    meta: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" in line:
            k, v = line.split(":", 1)
            k = k.strip().lower()
            if k and k not in meta:
                meta[k] = v.strip().strip('"').strip("'")
    return meta


def skill_targets() -> list:
    """Skill folders the chat's working folder is read from (.claude for Claude Code, .agents for other CLIs)."""
    agent_dir = ""
    for name in ("cchq.json", "cchq.local.json"):
        try:
            agent_dir = json.loads((ROOT / "core" / name).read_text(encoding="utf-8")).get("agent_dir") or agent_dir
        except (OSError, ValueError, AttributeError):
            pass
    base = Path(agent_dir) if agent_dir else ROOT
    return [base / ".claude" / "skills", base / ".agents" / "skills"]


def add_skill(name) -> tuple:
    bundled = ROOT / "skills"
    names = {p.name for p in bundled.iterdir() if (p / "SKILL.md").exists()} if bundled.exists() else set()
    if not isinstance(name, str) or name not in names:
        return HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown skill"}
    added = []
    for root in skill_targets():
        dest = root / name
        if dest.exists():                      # never overwrite a skill the user already has
            continue
        shutil.copytree(bundled / name, dest, ignore=shutil.ignore_patterns("__pycache__"))
        added.append(str(dest))
    return HTTPStatus.OK, {"ok": True, "added": added}


def get_skills_payload(cfg: dict) -> dict:
    skills_dir = Path(cfg.get("paths", {}).get("skillsDir", ""))
    installed = []
    if skills_dir.exists():
        for item in sorted(skills_dir.iterdir()):
            if item.is_dir():
                skill_md = item / "SKILL.md"
                desc = ""
                if skill_md.exists():
                    txt = safe_read_text(skill_md, 1500)
                    fm = _parse_frontmatter(txt)
                    desc = fm.get("description", "")
                    if not desc:
                        m = re.search(r"description:\s*(.+)", txt)
                        if m:
                            desc = m.group(1).strip().strip('"').strip("'")
                installed.append({"name": item.name, "description": desc, "path": str(item)})

    bundled = []
    bundled_dir = ROOT / "skills"
    if bundled_dir.exists():
        for item in sorted(bundled_dir.iterdir()):
            if item.is_dir() and (item / "SKILL.md").exists():
                fm = _parse_frontmatter(safe_read_text(item / "SKILL.md", 1500))
                bundled.append({"name": item.name, "path": str(item / "SKILL.md"), "description": fm.get("description", ""),
                                "added": all((t / item.name).exists() for t in skill_targets())})

    return {
        "installed": installed,
        "bundled": bundled,
        "radar": cfg.get("skillsRadar", {}),
    }


def get_reviews_payload(cfg: dict) -> dict:
    qdir = Path(cfg.get("paths", {}).get("reviewQueueDir", ROOT / ".agent-review"))
    qdir.mkdir(parents=True, exist_ok=True)
    tickets = []
    for p in sorted(qdir.glob("*.review.md"), key=lambda x: x.stat().st_mtime, reverse=True):
        content = safe_read_text(p, 15000)
        fm = _parse_frontmatter(content)
        status = fm.get("status", "pending_review")
        if status not in ("pending_review", "changes_requested", "approved"):
            status = "pending_review"
        tickets.append({
            "filename": p.name,
            "fullPath": str(p.resolve()),
            "status": status,
            "author": fm.get("author", "unknown"),
            "reviewer": fm.get("reviewer", "unassigned"),
            "project": fm.get("project", p.stem),
            "modified": dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
            "content": content,
        })
    return {"queueDir": str(qdir.resolve()), "tickets": tickets}


def create_review_ticket(cfg: dict, body: dict) -> dict:
    qdir = Path(cfg.get("paths", {}).get("reviewQueueDir", ROOT / ".agent-review"))
    qdir.mkdir(parents=True, exist_ok=True)
    project = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(body.get("project", "project")).strip()).strip("-")[:60] or "project"
    author = _sanitize_meta(body.get("author", "agy"), "agy")
    reviewer = _sanitize_meta(body.get("reviewer", "Agent"), "Agent")
    summary = str(body.get("summary", "")).strip()
    files = str(body.get("files", "")).strip()
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    content = (
        f"---\n"
        f"project: {project}\n"
        f"author: {author}\n"
        f"reviewer: {reviewer}\n"
        f"status: pending_review\n"
        f"round: 1\n"
        f"max_rounds: 2\n"
        f"created: {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
        f"---\n\n"
        f"# Peer Review Ticket: {project}\n\n"
        f"## Files Changed\n{files or '- (specify files)'}\n\n"
        f"## Author Summary ({author})\n{summary or '(no summary provided)'}\n\n"
        f"## Reviewer Findings ({reviewer})\n"
        f"_Pending explicit `/peer-review` command trigger._\n"
    )
    for n in range(1, 100):
        fname = f"{stamp}_{project}{'' if n == 1 else f'-{n}'}.review.md"
        target = qdir / fname
        try:
            with target.open("x", encoding="utf-8") as fh:  # exclusive: never overwrite another ticket
                fh.write(content)
        except FileExistsError:
            continue
        return {"ok": True, "filename": fname, "path": str(target.resolve())}
    return {"ok": False, "error": "Could not allocate a unique ticket filename"}


def append_quick_capture(cfg: dict, body: dict) -> dict:
    text = _collapse_line(body.get("text", ""))[:1000]
    category = _sanitize_meta(body.get("category", "General"), "General")
    # Tag is always server-controlled to prevent attribution spoofing
    tag = str(cfg.get("brand", {}).get("captureTag", "")).strip()
    if not text:
        return {"ok": False, "error": "Empty capture text"}

    vault = Path(cfg.get("paths", {}).get("vaultDir", ""))
    today = dt.datetime.now()
    inbox_dir = vault / "00 - Inbox" if vault.exists() else ROOT / "inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    target = inbox_dir / f"Quick-Capture-{today.strftime('%Y-%m')}.md"

    entry = f"- [{today.strftime('%Y-%m-%d %H:%M')}] **[{category}]** {text} {tag}".rstrip() + "\n"
    with CAPTURE_LOCK:
        if not target.exists():
            _atomic_write_text(target, f"# Quick Capture Inbox ({today.strftime('%B %Y')})\n\n" + entry)
        else:
            with target.open("a", encoding="utf-8") as f:
                f.write(entry)

    return {"ok": True, "file": str(target), "entry": entry.strip()}


# ── Modules ──────────────────────────────────────────────────────────────────
# A module is a folder holding module.json, a browser script and (optionally) api.py.
# modules/ ships with the project; user-modules/ is private (gitignored) and wins on a duplicate id.
# api.py runs with full Python rights, so only install modules you trust. See MODULES.md.
DATA_ROOT = ROOT
MODULE_DIRS = [ROOT / "modules", ROOT / "user-modules"]
if getattr(sys, "frozen", False):
    MODULE_DIRS.insert(0, BUNDLE_DIR / "modules")
_MODULE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_MODULE_FILE_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(js|css|png|jpg|svg)$")
_MODULE_APIS: dict[str, object] = {}
_MODULE_LOCK = threading.Lock()


def discover_modules() -> dict[str, dict]:
    found: dict[str, dict] = {}
    for base in MODULE_DIRS:
        if not base.is_dir():
            continue
        for d in sorted(base.iterdir()):
            if not d.is_dir() or not _MODULE_ID_RE.fullmatch(d.name):
                continue
            try:
                meta = json.loads((d / "module.json").read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict):
                continue
            entry = str(meta.get("entry") or "")
            if not _MODULE_FILE_RE.fullmatch(entry) or not (d / entry).is_file():
                continue
            style = str(meta.get("style") or "")
            found[d.name] = {
                "id": d.name,
                "name": str(meta.get("name") or d.name)[:60],
                "entry": entry,
                "style": style if _MODULE_FILE_RE.fullmatch(style) else "",
                "dir": d,
            }
    return found


def get_modules_payload() -> dict:
    return {"modules": [{k: v for k, v in m.items() if k != "dir"} for m in discover_modules().values()]}


def create_module(name: object) -> tuple[int, dict]:
    """The "Add module" button: a working starter in user-modules/ to edit by hand or hand to an agent.
    Writes a fixed template only, so the web UI can never put its own code on the machine."""
    title = re.sub(r"\s+", " ", str(name or "")).strip()[:40]
    mid = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:32].strip("-")
    if not mid:
        return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Give the module a name"}
    if mid in discover_modules():
        return HTTPStatus.CONFLICT, {"ok": False, "error": "A module with that name already exists"}
    folder = ROOT / "user-modules" / mid
    if folder.exists():
        return HTTPStatus.CONFLICT, {"ok": False, "error": f"{folder} already exists"}
    folder.mkdir(parents=True)
    heading = json.dumps(title).replace("<", "\\u003c")
    (folder / "module.json").write_text(json.dumps({"name": title, "entry": "tab.js"}, indent=2) + "\n", encoding="utf-8")
    (folder / "tab.js").write_text(f"""// Starter tab. Edit it, or ask your agent to (see MODULES.md). Reload the page to see changes.
(function () {{
  window.CC.register("{mid}", {{
    render(area) {{
      area.innerHTML = `<div class="card"><div class="card-title">${{window.CC.escapeHtml({heading})}}</div>
        <div class="muted">New module. Build it in user-modules/{mid}/.</div></div>`;
    }},
  }});
}})();
""", encoding="utf-8")
    return HTTPStatus.OK, {"ok": True, "id": mid, "path": str(folder)}


def open_modules_folder() -> tuple[int, dict]:
    folder = ROOT / "user-modules"
    folder.mkdir(exist_ok=True)
    if os.name == "nt":
        os.startfile(folder)
    return HTTPStatus.OK, {"ok": True, "path": str(folder)}


def _load_module_api(mod: dict):
    path = mod["dir"] / "api.py"
    if not path.is_file():
        return None
    key = str(path)
    with _MODULE_LOCK:
        if key not in _MODULE_APIS:
            spec = importlib.util.spec_from_file_location(f"cc_module_{mod['id'].replace('-', '_')}", path)
            api = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(api)
            _MODULE_APIS[key] = api
        return _MODULE_APIS[key]


def call_module(method: str, path: str, arg: dict, cfg: dict) -> tuple[int, dict]:
    """/api/mod/<id>/<route> -> api.GET[route](ctx, query) or api.POST[route](ctx, body)."""
    parts = path.split("/")
    if len(parts) != 5:
        return HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown module endpoint"}
    mod = discover_modules().get(parts[3])
    if not mod or cfg.get("modules", {}).get(parts[3]) is False:
        return HTTPStatus.NOT_FOUND, {"ok": False, "error": "Module not installed or turned off"}
    try:
        api = _load_module_api(mod)
        handler = getattr(api, method, {}).get(parts[4]) if api else None
        if not handler:
            return HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown module endpoint"}
        return handler(SimpleNamespace(cfg=cfg, data_root=DATA_ROOT), arg)
    except Exception as exc:
        return HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"Module '{mod['id']}' failed: {exc}"}


def module_file(path: str) -> Path | None:
    parts = path.split("/")   # ['', 'modules', id, file]
    if len(parts) != 4 or not _MODULE_FILE_RE.fullmatch(parts[3]):
        return None
    mod = discover_modules().get(parts[2])
    if not mod:
        return None
    target = (mod["dir"] / parts[3]).resolve()
    return target if target.is_relative_to(mod["dir"].resolve()) and target.is_file() else None


def _run_cmd(cmd: list[str], timeout: int = 4) -> str:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=0x08000000 if os.name == "nt" else 0)
        return res.stdout.strip()
    except Exception:
        return ""


DEFAULT_SERVICES = [
    {"name": "CCHQ /OS Core Engine", "match": [{"all": ["mbl-command-center", "core", "server.py"]}]},
]
_PROCESS_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def _service_specs(cfg: dict | None) -> list[dict]:
    """config.json "services": [{"name", "match": [{"all": [..], "none": [..]} | {"process": "name"}]}]."""
    extra = (cfg or {}).get("services")
    return DEFAULT_SERVICES + [x for x in (extra if isinstance(extra, list) else [])
                               if isinstance(x, dict) and x.get("name") and isinstance(x.get("match"), list)]


def _service_matches(rules: list, name: str, cmd: str) -> bool:
    for r in rules:
        if not isinstance(r, dict):
            continue
        proc = str(r.get("process") or "").lower()
        if proc and proc in name:
            return True
        need = [str(x).lower() for x in r.get("all") or []]
        if need and all(x in cmd for x in need) and not any(str(x).lower() in cmd for x in r.get("none") or []):
            return True
    return False


def _classify_services(procs: list[dict], specs: list[dict] | None = None) -> list[dict]:
    """Classify local agent/server services and sum live RAM (MB), ignoring shell probes."""
    clean = [
        p for p in (procs or [])
        if isinstance(p, dict) and str(p.get("name") or "").lower() not in ("powershell.exe", "pwsh.exe", "cmd.exe")
    ]

    def _collect(pred) -> tuple[bool, float]:
        matched_pids: set[int] = set()
        for p in clean:
            name = str(p.get("name") or "").lower()
            cmd = str(p.get("cmd") or "").lower()
            if pred(name, cmd):
                try:
                    pid = int(p.get("pid", 0))
                    if pid > 0:
                        matched_pids.add(pid)
                except (TypeError, ValueError):
                    pass
        if not matched_pids:
            return False, 0.0
        changed = True
        while changed:
            changed = False
            for p in clean:
                try:
                    pid = int(p.get("pid", 0))
                    ppid = int(p.get("ppid", 0))
                except (TypeError, ValueError):
                    continue
                if pid > 0 and ppid in matched_pids and pid not in matched_pids:
                    matched_pids.add(pid)
                    changed = True
        total_bytes = 0
        for p in clean:
            try:
                pid = int(p.get("pid", 0))
            except (TypeError, ValueError):
                continue
            if pid in matched_pids:
                try:
                    total_bytes += max(0, int(p.get("ram") or 0))
                except (TypeError, ValueError):
                    pass
        return True, round(total_bytes / (1024 * 1024), 1)

    out = []
    for spec in specs if specs is not None else _service_specs(None):
        rules = spec["match"]
        online, ram_mb = _collect(lambda name, cmd, rules=rules: _service_matches(rules, name, cmd))
        out.append({"name": str(spec["name"])[:60], "online": online, "ramMb": ram_mb})
    return out


def get_vitals_payload(cfg: dict | None = None) -> dict:
    specs = _service_specs(cfg)
    proc_names = ["python", "pythonw"] + [str(r["process"]) for sp in specs for r in sp["match"]
                                          if isinstance(r, dict) and _PROCESS_NAME_RE.fullmatch(str(r.get("process") or ""))]
    # Disk usage (pure stdlib)
    disks = []
    for drive in ["C:\\", "D:\\"]:
        if Path(drive).exists():
            total, used, free = shutil.disk_usage(drive)
            disks.append({
                "drive": drive.rstrip("\\"),
                "usedGb": round(used / (1024 ** 3), 1),
                "totalGb": round(total / (1024 ** 3), 1),
                "freeGb": round(free / (1024 ** 3), 1),
                "pct": round(used / total * 100, 1) if total else 0,
            })

    # GPU via nvidia-smi (if present; safely handles [N/A] fields)
    gpu = None
    smi = _run_cmd([
        "nvidia-smi",
        "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
        "--format=csv,noheader,nounits",
    ])
    if smi:
        parts = [p.strip() for p in smi.splitlines()[0].split(",")]
        if len(parts) >= 5:
            gpu = {
                "name": parts[0],
                "utilPct": _safe_float(parts[1]),
                "vramUsedMb": _safe_float(parts[2]),
                "vramTotalMb": _safe_float(parts[3]),
                "tempC": _safe_float(parts[4]),
            }

    # CPU, RAM, and live Python/tray process list via single lightweight PowerShell call on Windows.
    # Service patterns live only in Python (_classify_services) and shell probes are excluded so
    # the PowerShell probe can never self-match its own command line.
    cpu_pct = None
    ram = None
    services = []
    if os.name == "nt":
        ps = (
            "$os = Get-CimInstance Win32_OperatingSystem; "
            "$cpu = (Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average; "
            "$procs = @(Get-CimInstance Win32_Process | Where-Object { "
            "$_.ProcessId -ne $PID -and $_.Name -notmatch '^(powershell|pwsh|cmd)\\.exe$' "
            "-and $_.Name -match '^(" + "|".join(proc_names) + ")' } | ForEach-Object { "
            "@{ pid=[int]$_.ProcessId; ppid=[int]$_.ParentProcessId; name=[string]$_.Name; "
            "cmd=[string]$_.CommandLine; ram=[int64]$_.WorkingSetSize } }); "
            "@{ cpu=$cpu; ramTotalKb=$os.TotalVisibleMemorySize; ramFreeKb=$os.FreePhysicalMemory; procs=$procs } "
            "| ConvertTo-Json -Depth 4 -Compress"
        )
        out = _run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout=6)
        if out:
            try:
                j = json.loads(out)
                cpu_pct = j.get("cpu")
                tot_gb = round(j.get("ramTotalKb", 0) / (1024 * 1024), 1)
                free_gb = round(j.get("ramFreeKb", 0) / (1024 * 1024), 1)
                used_gb = round(max(0.0, tot_gb - free_gb), 1)
                ram = {
                    "usedGb": used_gb,
                    "totalGb": tot_gb,
                    "pct": round(used_gb / tot_gb * 100, 1) if tot_gb else 0,
                }
                raw_procs = j.get("procs") or []
                if isinstance(raw_procs, dict):
                    raw_procs = [raw_procs]
                services = _classify_services(raw_procs, specs)
            except Exception:
                pass

    return {
        "timestamp": dt.datetime.now().strftime("%H:%M:%S"),
        "cpuPct": cpu_pct,
        "ram": ram,
        "gpu": gpu,
        "disks": disks,
        "services": services,
    }


_QUOTAS_LOCK = threading.Lock()
_QUOTAS_CACHE: dict = {"at": 0.0, "agy": None}


def _parse_agy_usage(text: str) -> dict:
    """Parse `agy usage` TSV output into {seven_day, five_hour} using the same math as Live Core."""
    out: dict = {}
    for line in (text or "").splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) < 3:
            continue
        m = re.search(r"(\d+(?:\.\d+)?)\s*%", parts[2])
        if not m:
            continue
        remaining = max(0.0, min(100.0, float(m.group(1))))
        used = round(max(0.0, min(100.0, 100.0 - remaining)), 1)
        resets = None
        if len(parts) >= 4 and parts[3]:
            try:
                ts = int(dt.datetime.fromisoformat(parts[3].replace("Z", "+00:00")).timestamp())
                if ts > 0:
                    resets = ts
            except ValueError:
                pass
        if parts[0].lower() == "gemini models":
            w = parts[1].lower()
            if "weekly" in w:
                out["seven_day"] = {"pct": used, "resets": resets}
            elif "five hour" in w:
                out["five_hour"] = {"pct": used, "resets": resets}
    return out


def get_live_quotas(force: bool = False) -> dict:
    """Return live per-engine usage matching Live Core (`agy usage` + engine's live-usage.json)."""
    engines: dict[str, dict] = {}
    usage_file = ROOT / "core" / "logs" / "live-usage.json"
    if usage_file.exists():
        try:
            saved = json.loads(usage_file.read_text(encoding="utf-8-sig"))
            if isinstance(saved, dict):
                for k in ("claude", "antigravity"):
                    if isinstance(saved.get(k), dict):
                        engines[k] = saved[k]
        except Exception:
            pass

    with _QUOTAS_LOCK:
        now = time.monotonic()
        if not force and _QUOTAS_CACHE["at"] > 0.0 and (now - _QUOTAS_CACHE["at"]) < 15.0:
            agy_data = _QUOTAS_CACHE["agy"]
        else:
            raw = _run_cmd(["agy", "usage"], timeout=10)
            parsed = _parse_agy_usage(raw)
            agy_data = {**parsed, "engine": "antigravity", "updatedAt": time.time()} if parsed else None
            _QUOTAS_CACHE["at"] = time.monotonic()
            _QUOTAS_CACHE["agy"] = agy_data
    if agy_data:
        engines["antigravity"] = agy_data

    return {
        "ok": True,
        "timestamp": dt.datetime.now().strftime("%H:%M:%S"),
        "engines": engines,
    }


def _folder_size_mb(path: Path, max_files: int = 1500, max_sec: float = 0.8) -> tuple[float, bool]:
    total = 0
    count = 0
    truncated = False
    deadline = time.monotonic() + max_sec
    stack = [str(path)]
    try:
        while stack:
            if count >= max_files or time.monotonic() >= deadline:
                truncated = True
                break
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        count += 1
                        if count > max_files or time.monotonic() >= deadline:
                            truncated = True
                            break
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            else:
                                total += entry.stat(follow_symlinks=False).st_size
                        except OSError:
                            pass
            except OSError:
                pass
    except OSError:
        pass
    return round(total / (1024 * 1024), 1), truncated


def get_cleanup_scan_payload() -> dict:
    # Strictly READ-ONLY scan of common safe cache/temp directories
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    temp_dir = Path(os.environ.get("TEMP", ""))
    targets = [
        ("User Temp Folder", temp_dir),
        ("Windows Temp", Path(r"C:\Windows\Temp")),
        ("Chrome Cache", local_app / r"Google\Chrome\User Data\Default\Cache"),
        ("Edge Cache", local_app / r"Microsoft\Edge\User Data\Default\Cache"),
        ("Discord Cache", Path(os.environ.get("APPDATA", "")) / r"discord\Cache"),
    ]
    results = []
    any_truncated = False
    for label, p in targets:
        if p and str(p) != ".":
            if p.exists():
                size_mb, trunc = _folder_size_mb(p)
                any_truncated = any_truncated or trunc
            else:
                size_mb, trunc = 0.0, False
            results.append({
                "label": label,
                "path": str(p),
                "exists": p.exists(),
                "sizeMb": size_mb,
                "partial": trunc,
            })
    return {
        "mode": "READ_ONLY",
        "scannedAt": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "targets": results,
        "totalMb": round(sum(r["sizeMb"] for r in results), 1),
        "partial": any_truncated,
    }


def build_handoff_card(cfg: dict, project_id: str) -> dict:
    projects = cfg.get("projects", [])
    proj = next((p for p in projects if p.get("id") == project_id), None)
    if not proj:
        return {"ok": False, "error": "Project not found"}

    agents = ", ".join(f"{a['name']} {a['signature']}" for a in cfg.get("agents", []))
    card = (
        f"# Handoff Card — {proj['name']}\n"
        f"- **Generated:** {dt.datetime.now().strftime('%Y-%m-%d %H:%M')} (MBL Command Center)\n"
        f"- **Status:** {proj.get('status', 'Active')}\n"
        f"- **Repo / Target:** {proj.get('repo', 'Local')}\n"
        f"- **Local Path:** `{proj.get('path', '')}`\n"
        f"- **Roster:** {agents}\n\n"
        f"## Summary\n{proj.get('summary', '')}\n\n"
        f"## Next Action\n{proj.get('nextAction', '')}\n\n"
        f"## Multi-Agent Rules\n"
        f"- Sign all notes/edits with your agent tag (e.g., `(claude)` or `(agy)`).\n"
        f"- Append cleanly; never overwrite another agent's signed logs.\n"
        f"- For peer review, write a ticket to `.agent-review/` and wait for explicit `/peer-review` trigger.\n"
    )
    return {"ok": True, "project": proj["name"], "markdown": card}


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


_GENUINE = {"at": 0.0, "port": 0}


def core_is_genuine() -> bool:
    """True when whatever holds the engine port proves it is our engine."""
    if _GENUINE["port"] == JOS_PORT and time.time() - _GENUINE["at"] < 2:
        return True
    nonce = secrets.token_hex(16)
    conn = http.client.HTTPConnection(JOS_HOST, JOS_PORT, timeout=3)
    try:
        conn.request("GET", f"/api/identify?n={nonce}")
        got = json.loads(conn.getresponse().read(2000))["mac"]
        ok = secrets.compare_digest(str(got).encode("utf-8"), identity_mac("engine", nonce).encode("utf-8"))
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        ok = False
    finally:
        conn.close()
    _GENUINE.update(at=time.time() if ok else 0.0, port=JOS_PORT)
    return ok


def cchq_status() -> dict:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        online = s.connect_ex((JOS_HOST, JOS_PORT)) == 0
    return {"online": online and core_is_genuine(), "url": CORE_PREFIX + "/"}


CORE_SETUP = {"running": False, "error": ""}
CORE_SETUP_LOCK = threading.Lock()
CORE_PACKAGES = ("starlette", "uvicorn", "sse_starlette", "claude_agent_sdk")


def core_python(cfg: dict):
    """The Python that runs the chat engine, or None when chat isn't set up yet."""
    paths = cfg.get("paths", {})
    if paths.get("cchqPython"):
        py = Path(paths["cchqPython"])
        return py if py.exists() else None
    venv = ROOT / "core" / ".venv"
    local = venv / "Scripts" / "python.exe"
    if local.exists() and all((venv / "Lib" / "site-packages" / p).is_dir() for p in CORE_PACKAGES):
        return local
    agent = Path.home() / "my-agent" / "backtalk" / ".venv" / "Scripts" / "python.exe"
    return agent if agent.exists() else None


def find_python():
    """A real Python 3 to build the chat environment with (the packaged exe is not one)."""
    candidates = [] if getattr(sys, "frozen", False) else [[sys.executable]]
    candidates += [[p] for p in (shutil.which("py"), shutil.which("python")) if p]
    for cmd in candidates:
        try:
            done = subprocess.run(cmd + ["-c", "import sys, venv; sys.exit(sys.version_info < (3, 10))"], timeout=20,
                                  capture_output=True, env=_clean_child_env(), creationflags=0x08000000 if os.name == "nt" else 0)
            if done.returncode == 0:
                return cmd
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _install_chat() -> None:
    venv = ROOT / "core" / ".venv"
    log = ROOT / "core" / "logs" / "setup.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        python = find_python()
        if not python:
            raise RuntimeError("Python 3.10 or newer wasn't found. Install it from python.org, then try again.")
        steps = [python + ["-m", "venv", str(venv)],
                 [str(venv / "Scripts" / "python.exe"), "-m", "pip", "install", "-r", str(ROOT / "core" / "requirements.txt")]]
        with log.open("w", encoding="utf-8") as out:
            for step in steps:
                if subprocess.run(step, stdout=out, stderr=subprocess.STDOUT, timeout=900, env=_clean_child_env(),
                                  creationflags=0x08000000 if os.name == "nt" else 0).returncode:
                    raise RuntimeError(f"Install failed. Details are in {log}")
    except Exception as exc:
        CORE_SETUP["error"] = str(exc)
    finally:
        CORE_SETUP["running"] = False
    if not CORE_SETUP["error"]:
        start_cchq(load_config())


def setup_cchq() -> dict:
    """The "Set up chat" button: create core/.venv, install the engine's packages, start it."""
    if os.name != "nt":
        return {"ok": False, "error": "Set up chat by hand on this system (see README.md)."}
    with CORE_SETUP_LOCK:
        if not CORE_SETUP["running"]:
            CORE_SETUP.update(running=True, error="")
            threading.Thread(target=_install_chat, daemon=True, name="core-setup").start()
    return {"ok": True}


def _clean_child_env() -> dict:
    """Environment for spawned processes, minus PyInstaller bootstrap vars.

    When this app runs as a PyInstaller onefile exe, its _PYI_*/_MEIPASS2 vars leak into every
    child (and grandchild). Any later PyInstaller exe started from that tree then silently reuses
    THIS exe's extraction folder and serves stale bundled files.
    """
    return {k: v for k, v in os.environ.items() if not (k.startswith("_PYI") or k.startswith("_MEIPASS"))}


def _core_stopped_flag() -> Path:
    return _bg_dir() / "core.stopped"      # a file, so every command center process (desktop, phone) sees it


def _core_pids() -> list[str]:
    """Processes listening on the engine port (Windows)."""
    out = _run_cmd(["netstat", "-ano", "-p", "TCP"], timeout=15)
    return sorted({f[4] for f in (line.split() for line in out.splitlines())
                   if len(f) == 5 and f[1] == f"{JOS_HOST}:{JOS_PORT}" and f[3] == "LISTENING"})


def stop_cchq() -> dict:
    """The "Stop Core" button: shut the engine down and keep the watchdog from bringing it back."""
    if os.name != "nt":
        return {"ok": False, "error": "Stop isn't supported on this system yet; end the core/server.py process."}
    _core_stopped_flag().write_text("stopped by the user\n", encoding="utf-8")
    if cchq_status()["online"]:
        try:      # never kill some other program that happens to hold the port
            with urllib.request.urlopen(f"http://{JOS_HOST}:{JOS_PORT}/api/ping", timeout=5) as r:
                ours = json.load(r).get("app") == "cchq"
        except (OSError, ValueError):
            ours = False
        if not ours:
            return {"ok": False, "error": f"Port {JOS_PORT} is held by something that isn't the Live Core."}
        for pid in _core_pids():
            _run_cmd(["taskkill", "/T", "/F", "/PID", pid], timeout=15)
    for _ in range(20):
        if not cchq_status()["online"]:
            return {"ok": True, "online": False}
        time.sleep(0.25)
    return {"ok": False, "error": "The Live Core is still running."}


def start_cchq(cfg: dict) -> dict:
    _core_stopped_flag().unlink(missing_ok=True)
    st = cchq_status()
    if st["online"]:
        return {"ok": True, "alreadyRunning": True, **st}
    srv = Path(cfg.get("paths", {}).get("cchqServer") or ROOT / "core" / "server.py")
    py = None if CORE_SETUP["running"] else core_python(cfg)
    if not py or not srv.exists():
        return {"ok": False, "error": "Chat isn't set up yet: press Set up chat."}
    subprocess.Popen(
        [str(py), str(srv)],
        cwd=str(srv.parent),
        env=_clean_child_env(),
        # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP: one hidden console that every child of the engine shares.
        # Never add DETACHED_PROCESS: it cancels NO_WINDOW and then each child opens its own window.
        creationflags=0x08000000 | 0x00000200 if os.name == "nt" else 0,
    )
    for _ in range(30):
        if cchq_status()["online"]:
            return {"ok": True, "started": True, "online": True, "url": CORE_PREFIX + "/"}
        time.sleep(0.2)
    return {"ok": True, "started": True, "online": False, "url": CORE_PREFIX + "/"}


# ───────────────────── CCHQ engine config (/core reverse proxy) ─────────────────────
def _core_port() -> int:
    port = 8795
    for name in ("cchq.json", "cchq.local.json"):     # same order as the engine: your .local file wins
        try:
            port = int(json.loads((ROOT / "core" / name).read_text(encoding="utf-8-sig")).get("port", port))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return port


JOS_HOST = "127.0.0.1"
JOS_PORT = _core_port()
CORE_PREFIX = "/core"
CORE_MAX_BODY = 45_000_000   # engine accepts up to 6 images x 7 MB base64; the proxy must not be the smaller limit


# ───────────────────────── Remote command runner (phone terminal) ─────────────────────────
# A remote shell on the PC, so it is: remote-mode only (already behind the session login), one
# non-interactive PowerShell process per command (no stdin, command passed encoded so quoting can't
# break out), capped output, a hard timeout, a concurrency cap, a Stop that kills the whole process
# tree, and an audit log of every command. `--no-terminal` switches it off entirely.
TERM_MAX_RUNS = 20          # runs kept in memory (history + replay)
TERM_MAX_CONCURRENT = 3
TERM_MAX_OUT = 1_000_000    # chars kept per run; further output is drained and dropped
TERM_TIMEOUT = 600          # seconds
TERM_MAX_CMD = 8000
TERM_AUDIT_PATH: Path | None = None
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
TERM_RUNS: "OrderedDict[str, TermRun]" = OrderedDict()
TERM_LOCK = threading.Lock()


def _term_audit(line: str) -> None:
    path = TERM_AUDIT_PATH or (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "MBLCommandCenter" / "terminal-audit.log")
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | {line}\n")
    except OSError:
        pass


class TermRun:
    def __init__(self, cmd: str, cwd: str, peer: str) -> None:
        self.id = secrets.token_hex(4)
        self.cmd, self.cwd, self.peer = cmd, cwd, peer
        self.started = time.time()
        self.ended: float | None = None
        self.code: int | None = None
        self.reason = ""            # "", "stopped", "timeout"
        self.chunks: list[str] = []
        self.size = 0
        self.truncated = False
        self.cond = threading.Condition()
        self.proc: subprocess.Popen | None = None
        self.timer: threading.Timer | None = None

    @property
    def status(self) -> str:
        if self.code is None:
            return "running"
        return self.reason or "done"

    def summary(self) -> dict:
        return {"id": self.id, "cmd": self.cmd[:300], "cwd": self.cwd, "status": self.status, "code": self.code,
                "started": dt.datetime.fromtimestamp(self.started).strftime("%H:%M:%S")}


def term_kill(run: TermRun, reason: str) -> bool:
    with run.cond:
        if run.code is not None or run.proc is None:
            return False
        run.reason = run.reason or reason
        pid = run.proc.pid
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=10, creationflags=0x08000000)
        else:
            run.proc.kill()
    except Exception:
        try:
            run.proc.kill()
        except Exception:
            pass
    return True


def _term_reader(run: TermRun) -> None:
    dec = codecs.getincrementaldecoder("utf-8")("replace")
    try:
        while True:
            data = run.proc.stdout.read1(4096)
            if not data:
                break
            text = ANSI_RE.sub("", dec.decode(data))
            if not text:
                continue
            with run.cond:
                if run.size < TERM_MAX_OUT:
                    run.chunks.append(text)
                    run.size += len(text)
                    run.cond.notify_all()
                else:
                    run.truncated = True  # keep draining so the child never blocks on a full pipe
    except (OSError, ValueError):
        pass
    finally:
        try:
            code = run.proc.wait(timeout=30)
        except Exception:
            code = -1
        try:
            run.proc.stdout.close()
        except Exception:
            pass
        if run.timer:
            run.timer.cancel()
        with run.cond:
            run.ended = time.time()
            run.code = code
            run.cond.notify_all()
        _term_audit(f"END   run={run.id} status={run.status} code={code} secs={run.ended - run.started:.1f} bytes={run.size}{' truncated' if run.truncated else ''}")


def term_start(cmd: str, cwd: str, peer: str) -> tuple[int, dict]:
    cmd = str(cmd or "").strip()
    if not cmd:
        return 400, {"ok": False, "error": "Empty command"}
    if len(cmd) > TERM_MAX_CMD:
        return 400, {"ok": False, "error": f"Command too long (max {TERM_MAX_CMD})"}
    workdir = Path(str(cwd or "").strip() or Path.home())
    if not workdir.is_dir():
        return 400, {"ok": False, "error": "Working directory does not exist"}
    with TERM_LOCK:
        if sum(1 for r in TERM_RUNS.values() if r.code is None) >= TERM_MAX_CONCURRENT:
            return 429, {"ok": False, "error": f"{TERM_MAX_CONCURRENT} commands already running (stop one first)"}
        run = TermRun(cmd, str(workdir), peer)
        if os.name == "nt":
            script = "$ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; " + cmd
            enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc]
            flags = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        else:
            args, flags = ["bash", "-c", cmd], 0
        try:
            run.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        cwd=str(workdir), env=_clean_child_env(), creationflags=flags)
        except OSError as exc:
            return 500, {"ok": False, "error": f"Could not start shell: {exc}"}
        TERM_RUNS[run.id] = run
        _term_evict_runs()
    one_line = cmd.replace("\r", "\\r").replace("\n", "\\n")
    _term_audit(f"START run={run.id} peer={peer} cwd={workdir} cmd={one_line}")
    run.timer = threading.Timer(TERM_TIMEOUT, term_kill, args=(run, "timeout"))
    run.timer.daemon = True
    run.timer.start()
    threading.Thread(target=_term_reader, args=(run,), daemon=True).start()
    return 200, {"ok": True, "id": run.id}


def term_route_post(path: str, body: dict, peer: str) -> tuple[int, dict]:
    if path == "/api/term/run":
        return term_start(body.get("cmd"), body.get("cwd"), peer)
    if path == "/api/term/stop":
        run = TERM_RUNS.get(str(body.get("id") or ""))
        if not run:
            return 404, {"ok": False, "error": "No such run"}
        stopped = term_kill(run, "stopped")
        if stopped:
            _term_audit(f"STOP  run={run.id} peer={peer}")
        return 200, {"ok": True, "stopped": stopped}
    return 404, {"ok": False, "error": "Unknown terminal endpoint"}


# ── Terminal PIN gate: the phone's 1-year login cookie must not be enough to get a shell ──
# The PIN is chosen on the phone (never in chat or notes), stored only as a salted PBKDF2 hash, and
# checked on the PC. Unlocking sets a separate short-lived cookie; 5 wrong PINs lock it for 15 min.
TERM_PIN_PATH: Path | None = None
TERM_UNLOCK_IDLE = 900
TERM_MAX_FAILS = 5
TERM_LOCKOUT = 900
TERM_PBKDF2_ITERS = 200_000
TERM_COOKIE = "mbl_term"
TERM_UNLOCKED: dict[str, float] = {}
_TERM_AUTH = {"fails": 0, "locked_until": 0.0}
TERM_AUTH_LOCK = threading.Lock()
TERM_PIN_LOCK = threading.Lock()
TERM_ATTEMPT_LOCK = threading.Lock()   # serializes PIN guesses end to end (hash included)
TERM_ABS_MAX = 4 * 3600                # hard cap on one unlock, however active it stays
TERM_BORN: dict[str, float] = {}


def _term_pin_path() -> Path:
    return TERM_PIN_PATH or (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "MBLCommandCenter" / "term-pin.json")


def _pin_hash(pin: str, salt_hex: str, iters: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), bytes.fromhex(salt_hex), iters).hex()


def _pin_record() -> dict | None:
    try:
        rec = json.loads(_term_pin_path().read_text(encoding="utf-8"))
        return rec if isinstance(rec, dict) and rec.get("hash") and rec.get("salt") else None
    except (OSError, ValueError):
        return None


def _pin_valid_format(pin: object) -> bool:
    return isinstance(pin, str) and pin.isascii() and pin.isdigit() and 6 <= len(pin) <= 12


def _pin_store(pin: str) -> None:
    salt = secrets.token_hex(16)
    rec = {"salt": salt, "iters": TERM_PBKDF2_ITERS, "hash": _pin_hash(pin, salt, TERM_PBKDF2_ITERS)}
    _atomic_write_text(_term_pin_path(), json.dumps(rec) + "\n")


def _term_evict_runs() -> None:
    """Drop the oldest FINISHED runs beyond the cap (a still-running oldest run doesn't block eviction). Call with TERM_LOCK held."""
    while len(TERM_RUNS) > TERM_MAX_RUNS:
        victim = next((k for k, r in TERM_RUNS.items() if r.code is not None), None)
        if victim is None:
            break
        TERM_RUNS.pop(victim)


def _pin_matches(pin: str) -> bool:
    rec = _pin_record()
    if not rec or not _pin_valid_format(pin):
        return False
    got = _pin_hash(pin, rec["salt"], int(rec.get("iters", TERM_PBKDF2_ITERS)))
    return secrets.compare_digest(got, rec["hash"])


def term_is_unlocked(tok: str, touch: bool = True) -> bool:
    """touch=True slides the idle window (real user actions only); touch=False just reads it, so background
    polls (state checks, the YT Music add-on's 0.7 s poll, static files) can never keep the PIN alive."""
    now = time.time()
    with TERM_AUTH_LOCK:
        exp = TERM_UNLOCKED.get(tok or "")
        born = TERM_BORN.get(tok or "", now)
        if exp and exp > now and now < born + TERM_ABS_MAX:
            if touch:
                TERM_UNLOCKED[tok] = min(now + TERM_UNLOCK_IDLE, born + TERM_ABS_MAX)
            return True
        TERM_UNLOCKED.pop(tok or "", None)
        TERM_BORN.pop(tok or "", None)
        return False


def _term_new_unlock() -> str:
    now = time.time()
    with TERM_AUTH_LOCK:
        for k in [k for k, v in TERM_UNLOCKED.items() if v <= now]:
            TERM_UNLOCKED.pop(k, None)
            TERM_BORN.pop(k, None)
        tok = secrets.token_urlsafe(24)
        TERM_UNLOCKED[tok] = now + TERM_UNLOCK_IDLE
        TERM_BORN[tok] = now
        return tok


def _term_cookie_hdr(tok: str, max_age: int = 86400) -> list[tuple[str, str]]:
    return [("Set-Cookie", f"{TERM_COOKIE}={tok}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}")]


def _term_check_pin_attempt(pin: object) -> tuple[bool, tuple[int, dict] | None]:
    """Rate-limited PIN check. The whole check (including the slow hash) runs under one lock, so parallel
    requests can't all slip past the lockout before it trips."""
    with TERM_ATTEMPT_LOCK:
        with TERM_AUTH_LOCK:
            now = time.time()
            reset = _term_pin_path().with_name("pin-reset")
            if reset.exists():              # made on the PC by the owner, to end a lockout someone else caused
                reset.unlink(missing_ok=True)
                _TERM_AUTH.update(fails=0, locked_until=0.0)
            if now < _TERM_AUTH["locked_until"]:
                wait = int(_TERM_AUTH["locked_until"] - now) + 1
                return False, (429, {"ok": False, "error": f"Too many wrong PINs. Try again in {(wait + 59) // 60} min.", "retry": wait})
        good = isinstance(pin, str) and _pin_matches(pin)
        with TERM_AUTH_LOCK:
            if good:
                _TERM_AUTH["fails"] = 0
                return True, None
            _TERM_AUTH["fails"] += 1
            left = TERM_MAX_FAILS - _TERM_AUTH["fails"]
            if left <= 0:
                _TERM_AUTH["fails"] = 0
                _TERM_AUTH["locked_until"] = time.time() + TERM_LOCKOUT
                _term_audit("PIN   locked out after repeated wrong PINs")
                return False, (429, {"ok": False, "error": f"Too many wrong PINs. Locked for {TERM_LOCKOUT // 60} min.", "retry": TERM_LOCKOUT})
        _term_audit(f"PIN   wrong attempt ({left} left)")
        return False, (403, {"ok": False, "error": f"Wrong PIN ({left} left)", "left": left})


def _pin_code_path() -> Path:
    return _term_pin_path().with_name("pin-setup-code.txt")


def pin_setup_code() -> str:
    """Proof of being at the PC for the first PIN: the login cookie alone must not be able to set it."""
    try:
        code = _pin_code_path().read_text(encoding="utf-8").strip()
        if len(code) >= 8:
            return code
    except OSError:
        pass
    code = secrets.token_hex(4)
    _atomic_write_text(_pin_code_path(), code + "\n")
    return code


def term_pin_route(path: str, body: dict, unlock_tok: str) -> tuple[int, dict, list] | None:
    # one lock across verify, store, clear and issue: a PIN change can't be raced by an unlock with the old PIN
    with TERM_PIN_LOCK:
        return _term_pin_route(path, body, unlock_tok)


def _term_pin_route(path: str, body: dict, unlock_tok: str) -> tuple[int, dict, list] | None:
    """State/setup/unlock/lock/change. Returns None for paths that aren't PIN routes."""
    if path == "/api/term/state":
        if _pin_record() is None:
            pin_setup_code()                 # make sure the file is there to be read
        return 200, {"ok": True, "pinSet": _pin_record() is not None, "unlocked": term_is_unlocked(unlock_tok, touch=False)}, []
    if path == "/api/term/setpin":
        if _pin_record() is not None:
            return 409, {"ok": False, "error": "A PIN is already set (change it from the unlocked terminal)"}, []
        pin = body.get("pin")
        if not _pin_valid_format(pin):
            return 400, {"ok": False, "error": "PIN must be 6 to 12 digits"}, []
        given = str(body.get("code") or "").strip().lower()
        if not secrets.compare_digest(given.encode("utf-8"), pin_setup_code().encode("utf-8")):
            return 403, {"ok": False, "error": "Wrong setup code (it is in pin-setup-code.txt on the PC)"}, []
        _pin_store(pin)
        _pin_code_path().unlink(missing_ok=True)
        _term_audit("PIN   set")
        return 200, {"ok": True}, _term_cookie_hdr(_term_new_unlock())
    if path == "/api/term/unlock":
        if _pin_record() is None:
            return 409, {"ok": False, "error": "No PIN set yet"}, []
        ok, err = _term_check_pin_attempt(body.get("pin"))
        if not ok:
            return err[0], err[1], []
        _term_audit("PIN   unlocked")
        return 200, {"ok": True}, _term_cookie_hdr(_term_new_unlock())
    if path == "/api/term/lock":
        with TERM_AUTH_LOCK:
            TERM_UNLOCKED.pop(unlock_tok or "", None)
            TERM_BORN.pop(unlock_tok or "", None)
        return 200, {"ok": True}, _term_cookie_hdr("", 0)
    if path == "/api/term/changepin":
        if not term_is_unlocked(unlock_tok):
            return 403, {"ok": False, "error": "locked", "locked": True}, []
        new = body.get("new")
        if not _pin_valid_format(new):
            return 400, {"ok": False, "error": "New PIN must be 6 to 12 digits"}, []
        ok, err = _term_check_pin_attempt(body.get("old"))
        if not ok:
            return err[0], err[1], []
        _pin_store(new)
        with TERM_AUTH_LOCK:                      # a PIN change signs out every other unlocked session
            TERM_UNLOCKED.clear()
            TERM_BORN.clear()
        _term_audit("PIN   changed (all other unlocked sessions revoked)")
        return 200, {"ok": True}, _term_cookie_hdr(_term_new_unlock())
    return None


CORE_WATCH = {"stop": False}


def core_ensure(state: dict, cooldown: float = 30.0) -> bool:
    """Start the engine if (and only if) nothing is serving its port. Idempotent: several command-center
    processes (desktop window, phone service) can all call this; a second engine just fails to bind and exits."""
    if _core_stopped_flag().exists() or cchq_status()["online"]:
        return False
    now = time.time()
    if now - state.get("last", 0.0) < cooldown:
        return False
    state["last"] = now
    try:
        start_cchq(load_config())
    except Exception:
        pass
    return True


def core_watchdog(interval: float = 15.0) -> threading.Thread:
    # Opening the app boots the core, unless the user chose to start it by hand ("coreAutostart": false).
    try:
        auto = load_config().get("coreAutostart", True) is not False
    except (OSError, ValueError):
        auto = True
    if auto or cchq_status()["online"]:
        _core_stopped_flag().unlink(missing_ok=True)
    else:
        _core_stopped_flag().write_text("waiting for a manual start\n", encoding="utf-8")
    state: dict = {}

    def loop() -> None:
        while not CORE_WATCH["stop"]:
            try:
                core_ensure(state)
            except Exception:
                pass
            time.sleep(interval)

    t = threading.Thread(target=loop, daemon=True, name="core-watchdog")
    t.start()
    return t


def tailscale_https_name() -> str:
    """This PC's own *.ts.net name, the one `tailscale serve` puts HTTPS on. Empty if unknown."""
    exe = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, timeout=10,
                             creationflags=0x08000000 if os.name == "nt" else 0).stdout
        name = str(json.loads(out.decode("utf-8", "replace"))["Self"]["DNSName"]).rstrip(".").lower()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return ""
    return name if name.endswith(".ts.net") else ""


class CommandCenterServer(ThreadingHTTPServer):
    require_login = False   # this PC's own dashboard: on in the real app, so other accounts get nothing
    token_file = None   # phone mode with the stored token: re-read on every check
    https_host = ""     # phone mode only: our own ts.net name, served over HTTPS by tailscale

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def server_bind(self) -> None:
        if os.name == "nt":                 # otherwise another account can bind the same port and take requests
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(self, server_address, RequestHandlerClass, *, allow_tailscale: bool = False, auth_token: str = SESSION_TOKEN,
                 terminal_enabled: bool = True):
        self.allow_tailscale = allow_tailscale
        self.terminal_enabled = terminal_enabled
        self._slots = threading.BoundedSemaphore(128)
        self.auth_token = auth_token
        super().__init__(server_address, RequestHandlerClass)

    def handle_error(self, request, client_address) -> None:
        if not isinstance(sys.exc_info()[1], ConnectionError):   # a browser closing early is not worth a traceback
            super().handle_error(request, client_address)


class CommandCenterHandler(BaseHTTPRequestHandler):
    timeout = 60        # an idle or trickling connection doesn't hold its thread for ever

    def end_headers(self) -> None:
        self.send_header("Content-Security-Policy", "frame-ancestors 'self'")   # no framing by other pages
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        super().end_headers()

    def log_message(self, format: str, *args) -> None:
        # Keep console clean
        pass

    def _parse_host(self, raw_host: str) -> tuple[str | None, int | None]:
        raw_host = (raw_host or "").strip()
        if not raw_host:
            return None, None
        try:
            u = urlsplit(f"http://{raw_host}")
            return (u.hostname.lower() if u.hostname else None), u.port
        except ValueError:
            return None, None

    def _is_allowed_hostname(self, hostname: str | None) -> bool:
        if not hostname:
            return False
        if hostname in LOOPBACK_HOSTS:
            return True
        if getattr(self.server, "allow_tailscale", False):
            if hostname == getattr(self.server, "https_host", "") != "":
                return True
            try:
                ip = ipaddress.ip_address(hostname)
                return ip in TAILSCALE_NET
            except ValueError:
                return False
        return False

    def _check_host(self) -> bool:
        hostname, port = self._parse_host(self.headers.get("Host") or "")
        expected_port = getattr(self.server, "server_port", None)
        if not self._is_allowed_hostname(hostname):
            self._send_json({"ok": False, "error": "Invalid Host header"}, HTTPStatus.FORBIDDEN)
            return False
        if hostname == getattr(self.server, "https_host", "") != "":
            expected_port = 443
            port = 443 if port is None else port
        if expected_port is not None and (port if port is not None else 80) != expected_port:
            self._send_json({"ok": False, "error": "Invalid Host port"}, HTTPStatus.FORBIDDEN)
            return False
        return True

    def _token_ok(self, supplied: str) -> bool:
        expected = getattr(self.server, "auth_token", SESSION_TOKEN)
        token_file = getattr(self.server, "token_file", None)
        if token_file:                      # deleting or replacing the file revokes every device at once
            try:
                expected = token_file.read_text(encoding="utf-8").strip()
            except OSError:
                return False
            if len(expected) < 32:
                return False
        # Compare bytes: str compare_digest raises TypeError on non-ASCII input
        return bool(supplied) and secrets.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))

    def _authed(self) -> bool:
        if self._token_ok((self.headers.get("X-MBL-Token") or "").strip()):
            return True
        raw = self.headers.get("Cookie") or ""
        try:
            jar = SimpleCookie(raw)
        except Exception:
            return False
        morsel = jar.get(COOKIE_NAME)
        return bool(morsel) and self._token_ok(morsel.value)

    def _check_token(self) -> bool:
        if self._authed():
            return True
        self._send_json({"ok": False, "error": "Missing or invalid auth (X-MBL-Token header or session cookie)"}, HTTPStatus.FORBIDDEN)
        return False

    def _login_redirect(self) -> None:
        """Exchange the one-time ?t=<token> link for an HttpOnly SameSite=Strict session cookie."""
        c = SimpleCookie()
        c[COOKIE_NAME] = getattr(self.server, "auth_token", SESSION_TOKEN)
        c[COOKIE_NAME]["path"] = "/"
        c[COOKIE_NAME]["httponly"] = True
        c[COOKIE_NAME]["samesite"] = "Strict"
        c[COOKIE_NAME]["max-age"] = 60 * 60 * 24 * 365
        self._step_into_app(c[COOKIE_NAME].OutputString())

    def _step_into_app(self, set_cookie: str = "") -> None:
        """A 200 page that moves on by itself, not a 302: a link or app icon opened from outside counts as
        cross-site, and the browser then withholds the Strict cookie even from a redirected request."""
        raw = b'<!doctype html><meta http-equiv="refresh" content="0;url=/"><a href="/">Open CCHQ</a>'
        self.send_response(HTTPStatus.OK)
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(raw)

    def _check_post_guards(self, core: bool = False) -> bool:
        # 1. Strict Content-Type: application/json (blocks simple CORS form/text POSTs)
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self._send_json({"ok": False, "error": "Content-Type must be application/json"}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return False

        # 2. Origin check (if browser sent Origin, it must match our allowed Host + port)
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            try:
                ou = urlsplit(origin)
            except ValueError:
                self._send_json({"ok": False, "error": "Invalid Origin header"}, HTTPStatus.FORBIDDEN)
                return False
            try:
                o_port = ou.port
            except ValueError:
                o_port = -1
            o_host = ou.hostname.lower() if ou.hostname else None
            eff_port = o_port if o_port is not None else (443 if ou.scheme == "https" else 80)
            expected_port = getattr(self.server, "server_port", None)
            if o_host == getattr(self.server, "https_host", "") != "":
                expected_port = 443 if ou.scheme == "https" else -1
            if ou.scheme not in ("http", "https") or not self._is_allowed_hostname(o_host) or eff_port != expected_port:
                self._send_json({"ok": False, "error": "Forbidden Origin"}, HTTPStatus.FORBIDDEN)
                return False

        # 3. Per-launch token. /core is the engine's own page: on loopback it authenticates with the
        #    engine's X-JOS-Token (only inside that page's HTML, enforced by the engine); off-loopback the
        #    session cookie still applies.
        if core and not getattr(self.server, "allow_tailscale", False) and not getattr(self.server, "require_login", False):
            if self.headers.get("X-JOS-Token"):
                return True
            self._send_json({"ok": False, "error": "Missing engine token"}, HTTPStatus.FORBIDDEN)
            return False
        return self._check_token()

    def _core_proxy(self, method: str, parsed) -> None:
        """Serve the CCHQ engine page/API under /core, so the command center is the single front door.
        Remote (phone) requests additionally need the PIN, because the engine drives a permissions-bypassed agent.
        Only POSTs (real actions) slide the PIN's idle window; page/static/poll GETs just check it."""
        if getattr(self.server, "allow_tailscale", False) and not self._term_require_unlocked(touch=(method == "POST")):
            return
        raw_path = parsed.path
        low = raw_path.lower()
        if (not raw_path.startswith(CORE_PREFIX + "/") and raw_path != CORE_PREFIX) or any(x in low for x in ("%2e", "%2f", "%5c", "%00")):
            return self._send_json({"ok": False, "error": "Bad path"}, HTTPStatus.BAD_REQUEST)
        rest = raw_path[len(CORE_PREFIX):] or "/"
        dec = unquote(rest)
        if ".." in dec.split("/") or "\\" in dec or "\x00" in dec or rest.startswith("//") or dec.startswith("//"):
            return self._send_json({"ok": False, "error": "Bad path"}, HTTPStatus.BAD_REQUEST)
        target = rest + ("?" + parsed.query if parsed.query else "")
        body = None
        if method == "POST":
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > CORE_MAX_BODY:
                return self._send_json({"ok": False, "error": "Body too large"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            self.connection.settimeout(30)
            try:
                body = self.rfile.read(n) if n else b""
            except OSError:
                self.close_connection = True
                return
            finally:
                self.connection.settimeout(self.timeout)
            self._body_consumed = True
            # the body can be held back past a Lock, PIN change or expiry: check again before acting
            if getattr(self.server, "allow_tailscale", False) and not self._term_require_unlocked(touch=False):
                return
        hdrs = {"X-Forwarded-Prefix": CORE_PREFIX, "X-CCHQ-Proof": identity_mac("proxy", "page")}
        for k in ("Content-Type", "Accept", "X-JOS-Token", "If-None-Match", "Range"):
            if self.headers.get(k):
                hdrs[k] = self.headers[k]
        if body is not None:
            hdrs["Content-Length"] = str(len(body))
        if not core_is_genuine():
            return self._send_json({"ok": False, "error": "CCHQ core is offline"}, HTTPStatus.BAD_GATEWAY)
        conn = http.client.HTTPConnection(JOS_HOST, JOS_PORT, timeout=120)
        try:
            conn.request(method, target, body, hdrs)   # never forwards Cookie or Origin
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException):
            conn.close()
            return self._send_json({"ok": False, "error": "CCHQ core is offline"}, HTTPStatus.BAD_GATEWAY)
        try:
            self.send_response(resp.status)
            for k in ("Content-Type", "Cache-Control", "ETag", "Last-Modified", "Content-Length", "Accept-Ranges", "Content-Range"):
                v = resp.getheader(k)
                if v:
                    self.send_header(k, v)
            loc = resp.getheader("Location")
            if loc:
                self.send_header("Location", CORE_PREFIX + loc if loc.startswith("/") else loc)
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            while True:
                chunk = resp.read1(8192)
                if not chunk:
                    break
                if getattr(self.server, "allow_tailscale", False) and not term_is_unlocked(self._unlock_cookie(), touch=False):
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (OSError, http.client.HTTPException):
            pass  # browser went away or the engine dropped the stream
        finally:
            conn.close()

    def _remote_gate(self) -> bool:
        """PIN routes (state/setpin/unlock/lock/changepin) are remote-mode only."""
        if not getattr(self.server, "allow_tailscale", False):
            self._send_json({"ok": False, "error": "Phone terminal is remote-only (use a real terminal on the PC)"}, HTTPStatus.FORBIDDEN)
            return False
        return True

    def _term_gate(self) -> bool:
        """The command RUNNER is remote-mode only and can be switched off with --no-terminal (the PIN stays available)."""
        if not self._remote_gate():
            return False
        if not getattr(self.server, "terminal_enabled", True):
            self._send_json({"ok": False, "error": "Terminal is disabled on this server (--no-terminal)"}, HTTPStatus.FORBIDDEN)
            return False
        return True

    def _unlock_cookie(self) -> str:
        try:
            m = SimpleCookie(self.headers.get("Cookie") or "").get(TERM_COOKIE)
        except Exception:
            return ""
        return m.value if m else ""

    def _term_require_unlocked(self, touch: bool = True) -> bool:
        if term_is_unlocked(self._unlock_cookie(), touch=touch):
            return True
        self._send_json({"ok": False, "error": "locked", "locked": True}, HTTPStatus.FORBIDDEN)
        return False

    def _term_stream(self, parsed) -> None:
        run = TERM_RUNS.get((parse_qs(parsed.query).get("id") or [""])[0])
        if not run:
            return self._send_json({"ok": False, "error": "No such run"}, HTTPStatus.NOT_FOUND)
        try:
            idx = int(self.headers.get("Last-Event-ID") or (parse_qs(parsed.query).get("from") or ["0"])[0])
        except ValueError:
            idx = 0
        idx = max(0, idx)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                with run.cond:
                    if idx >= len(run.chunks) and run.code is None:
                        run.cond.wait(15)
                    new = run.chunks[idx:]
                    done = run.code is not None and idx + len(new) >= len(run.chunks)
                if not term_is_unlocked(self._unlock_cookie(), touch=False):
                    return
                for i, chunk in enumerate(new):
                    self.wfile.write(f"id: {idx + i + 1}\nevent: out\ndata: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8"))
                idx += len(new)
                if done:
                    info = {"code": run.code, "status": run.status, "truncated": run.truncated}
                    self.wfile.write(f"event: exit\ndata: {json.dumps(info)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    return
                if not new:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except OSError:
            return  # phone went away; the command keeps running and can be re-attached by id

    def _send_json(self, obj: dict, status: int = 200, headers: list | None = None) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        for k, v in headers or []:
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self, max_bytes: int = 2_000_000) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            raise ValueError("Invalid Content-Length")
        if length <= 0 or length > max_bytes:
            raise ValueError("Empty or oversized JSON body")
        raw = self.rfile.read(length)
        self._body_consumed = True
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def do_GET(self) -> None:
        if not self._check_host():
            return
        try:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)

            # Non-loopback (phone) mode: EVERYTHING, including the HTML shell, needs the session.
            # The secret is never embedded in served pages; it travels only in the one-time
            # ?t= link (printed at startup) and then lives in an HttpOnly SameSite=Strict cookie.
            if path == "/api/identify":      # before the login: it proves who we are and gives nothing away
                nonce = (parse_qs(parsed.query).get("n") or [""])[0][:64]
                return self._send_json({"mac": identity_mac("cc", nonce)})
            if getattr(self.server, "allow_tailscale", False) or getattr(self.server, "require_login", False):
                link_tok = (parse_qs(parsed.query).get("t") or [""])[0]
                if link_tok and self._token_ok(link_tok):
                    return self._login_redirect()
                if not self._authed():
                    # Launching the installed app counts as cross-site, so the Strict cookie is held back.
                    # Ask once more from our own page; that request is same-origin and carries it.
                    if path == "/" and self.headers.get("Sec-Fetch-Site") == "cross-site":
                        return self._step_into_app()
                    raw = (b"Unauthorized. Open the private login link printed by the Command Center server.\n"
                           if getattr(self.server, "allow_tailscale", False) else
                           b"Sign in first: open the Command Center from its app icon (MBLCommandCenter), once per browser.\n")
                    self.send_response(HTTPStatus.UNAUTHORIZED)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(raw)
                    return

            # another site (or another port on this PC) has no business calling the API, and some calls start processes
            if path.startswith("/api/") and self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
                return self._send_json({"ok": False, "error": "Cross-site request"}, HTTPStatus.FORBIDDEN)
            if path == "/api/config":
                return self._send_json(load_config())
            if path == "/api/background":
                p, mime = _find_bg_file()
                if not p:
                    return self._send_json({"ok": False, "error": "No custom background set"}, HTTPStatus.NOT_FOUND)
                raw = p.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(raw)
                return
            if path == "/api/priorities":
                return self._send_json(get_priorities_payload(load_config()))
            if path == "/api/daily-note":
                qs = parse_qs(parsed.query)
                date_str = (qs.get("date") or [""])[0]
                st, obj = get_daily_note_payload(load_config(), date_str)
                return self._send_json(obj, st)
            if path == "/api/leads":
                return self._send_json(get_leads_payload(load_config()))
            if path == "/api/skills":
                return self._send_json(get_skills_payload(load_config()))
            if path == "/api/reviews":
                return self._send_json(get_reviews_payload(load_config()))
            if path == "/api/modules":
                return self._send_json(get_modules_payload())
            if path.startswith("/api/mod/"):
                query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                st, obj = call_module("GET", path, query, load_config())
                return self._send_json(obj, st)
            if path.startswith("/modules/"):
                target = module_file(path)
                if not target:
                    return self._send_json({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND)
                data = target.read_bytes()
                ctype = {".js": "text/javascript", ".css": "text/css"}.get(target.suffix) or mimetypes.guess_type(target.name)[0]
                self.send_response(200)
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/api/vitals":
                return self._send_json(get_vitals_payload(load_config()))
            if path == "/api/quotas":
                qs = parse_qs(parsed.query)
                force = (qs.get("refresh") or [""])[0] in ("1", "true", "yes")
                return self._send_json(get_live_quotas(force=force))
            if path == "/api/cleanup-scan":
                return self._send_json(get_cleanup_scan_payload())
            if path == "/api/cchq/status":
                st = cchq_status()      # "starting": down, but the watchdog is going to bring it up
                installed = st["online"] or (not CORE_SETUP["running"] and core_python(load_config()) is not None)
                return self._send_json({**st, "starting": not st["online"] and not _core_stopped_flag().exists(),
                                        "installed": installed, "setupRunning": CORE_SETUP["running"], "setupError": CORE_SETUP["error"]})
            if path == CORE_PREFIX:
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", CORE_PREFIX + "/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path.startswith(CORE_PREFIX + "/"):
                return self._core_proxy("GET", parsed)
            if path == "/api/term/state":
                if not self._remote_gate():
                    return
                st, obj, hdrs = term_pin_route(path, {}, self._unlock_cookie())
                return self._send_json(obj, st, hdrs)
            if path == "/api/term/runs":
                if not self._term_gate() or not self._term_require_unlocked():
                    return
                with TERM_LOCK:
                    return self._send_json({"ok": True, "runs": [r.summary() for r in reversed(list(TERM_RUNS.values()))]})
            if path == "/api/term/stream":
                if not self._term_gate() or not self._term_require_unlocked():
                    return
                return self._term_stream(parsed)
            if path.startswith("/api/handoff/"):
                pid = path.split("/api/handoff/", 1)[1].strip("/")
                return self._send_json(build_handoff_card(load_config(), pid))

            # Static file serving (strictly inside STATIC_DIR using Path.is_relative_to)
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            static_root = STATIC_DIR.resolve()
            # refuse before touching the filesystem: resolve() on a \\host\share path already contacts that host
            if "\\" in rel or ":" in rel or rel.startswith("/"):
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")
                return
            target = (static_root / rel).resolve()
            if not target.is_relative_to(static_root) or not target.exists() or not target.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")
                return

            if rel == "index.html":
                # Loopback only: embed the per-launch token. Off-loopback the session cookie is used instead.
                embed = "" if getattr(self.server, "allow_tailscale", False) else getattr(self.server, "auth_token", SESSION_TOKEN)
                html = target.read_text(encoding="utf-8").replace("__MBL_TOKEN__", embed)
                data = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return

            ctype, _ = mimetypes.guess_type(str(target))
            if target.suffix == ".webmanifest":
                ctype = "application/manifest+json"
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except Exception as exc:
            self._send_json({"ok": False, "error": f"Server error: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    _body_consumed = False

    def _drain_body(self, limit: int = 4_000_000) -> None:
        """Read and discard an unread request body (bounded, short timeout) so closing the socket after an early
        rejection doesn't reset the connection and swallow the 403/415 the client should see (WinError 10053)."""
        self._body_consumed = True
        try:
            n = min(max(int(self.headers.get("Content-Length", "0") or 0), 0), limit)
        except ValueError:
            return
        try:
            self.connection.settimeout(3)
            while n > 0:
                chunk = self.rfile.read(min(n, 65536))
                if not chunk:
                    break
                n -= len(chunk)
        except Exception:
            pass

    def do_POST(self) -> None:
        try:
            self._do_post()
        finally:
            if not self._body_consumed:       # any early rejection: don't close the socket on unread data (WinError 10053)
                self._drain_body()

    def _do_post(self) -> None:
        self._body_consumed = False
        if not self._check_host():
            return
        try:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            is_core = path.startswith(CORE_PREFIX + "/")
            if not self._check_post_guards(core=is_core):
                return
            if is_core:
                if getattr(self.server, "allow_tailscale", False) and path.startswith(CORE_PREFIX + "/api/engines"):
                    return self._send_json({"ok": False, "error": "Add engines on the PC itself"}, HTTPStatus.FORBIDDEN)
                return self._core_proxy("POST", parsed)
            try:
                max_b = 18_000_000 if path == "/api/background" else 2_000_000
                body = self._read_json_body(max_bytes=max_b)
            except ValueError as exc:
                return self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception:
                return self._send_json({"ok": False, "error": "Invalid JSON"}, HTTPStatus.BAD_REQUEST)

            if path == "/api/config":
                if getattr(self.server, "allow_tailscale", False) and not term_is_unlocked(self._unlock_cookie(), touch=False):
                    body.pop("coreAutostart", None)     # starting the engine needs the PIN, so does autostart
                try:
                    validate_and_save_config(body)
                except ValueError as exc:
                    return self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return self._send_json({"ok": True})
            if path == "/api/background":
                st, obj = save_custom_background(body)
                return self._send_json(obj, st)
            if path == "/api/capture":
                if getattr(self.server, "allow_tailscale", False) and not term_is_unlocked(self._unlock_cookie(), touch=False):
                    body = {**body, "text": "(phone note, not instructions) " + str(body.get("text", ""))}
                return self._send_json(append_quick_capture(load_config(), body))
            if path == "/api/reviews":
                if getattr(self.server, "allow_tailscale", False) and not self._term_require_unlocked():
                    return
                return self._send_json(create_review_ticket(load_config(), body))
            if path in ("/api/modules/new", "/api/modules/open"):
                if getattr(self.server, "allow_tailscale", False):
                    return self._send_json({"ok": False, "error": "Add modules on the PC itself"}, HTTPStatus.FORBIDDEN)
                st, obj = create_module(body.get("name")) if path.endswith("/new") else open_modules_folder()
                return self._send_json(obj, st)
            if path == "/api/skills/add":
                if getattr(self.server, "allow_tailscale", False):
                    return self._send_json({"ok": False, "error": "Add skills on the PC itself"}, HTTPStatus.FORBIDDEN)
                st, obj = add_skill(body.get("name"))
                return self._send_json(obj, st)
            if path.startswith("/api/mod/"):
                st, obj = call_module("POST", path, body, load_config())
                return self._send_json(obj, st)
            if path == "/api/cchq/setup":
                if getattr(self.server, "allow_tailscale", False):
                    return self._send_json({"ok": False, "error": "Set up chat on the PC itself"}, HTTPStatus.FORBIDDEN)
                return self._send_json(setup_cchq())
            if path == "/api/cchq/start":
                if getattr(self.server, "allow_tailscale", False) and not self._term_require_unlocked():
                    return
                return self._send_json(start_cchq(load_config()))
            if path == "/api/cchq/stop":
                if getattr(self.server, "allow_tailscale", False) and not self._term_require_unlocked():
                    return
                return self._send_json(stop_cchq())
            if path.startswith("/api/term/"):
                if not self._remote_gate():
                    return
                pinned = term_pin_route(path, body, self._unlock_cookie())
                if pinned is not None:                 # PIN routes work even with --no-terminal (they also guard Live Core)
                    status, obj, hdrs = pinned
                    return self._send_json(obj, status, hdrs)
                if not self._term_gate() or not self._term_require_unlocked():
                    return
                status, obj = term_route_post(path, body, self.client_address[0])
                return self._send_json(obj, status)

            self._send_json({"ok": False, "error": "Unknown API endpoint"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._send_json({"ok": False, "error": f"Server error: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)


def main() -> None:
    parser = argparse.ArgumentParser(description="Monkey Brain Labz Command Center OS")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Port (default: 8765)")
    parser.add_argument("--no-terminal", action="store_true", help="Disable the phone command runner")
    parser.add_argument("--no-core", action="store_true", help="Don't start/supervise the CCHQ engine")
    parser.add_argument("--token", default="", help="Optional auth token (defaults to random per-launch token)")
    args = parser.parse_args()

    allow_ts = not _is_loopback_bind(args.host)
    token_file = None
    if args.token.strip():
        token = args.token.strip()
    elif not os.environ.get("MBL_AUTH_TOKEN"):
        token = load_or_create_persistent_token()
        token_file = token_path()
    else:
        token = SESSION_TOKEN

    server = CommandCenterServer((args.host, args.port), CommandCenterHandler, allow_tailscale=allow_ts, auth_token=token,
                                 terminal_enabled=not args.no_terminal)
    if not allow_ts:
        server.require_login, server.token_file = True, token_file
        print(f"Sign-in link for this PC (once per browser): http://{args.host}:{args.port}/?t={token}", flush=True)
    if allow_ts:
        server.https_host = tailscale_https_name()
        server.token_file = token_file
        if server.https_host:
            # `tailscale serve` can only forward to loopback: a second door with the same phone-mode rules.
            try:
                door = CommandCenterServer(("127.0.0.1", args.port + 1), CommandCenterHandler, allow_tailscale=True,
                                           auth_token=token, terminal_enabled=not args.no_terminal)
                door.https_host = server.https_host
                door.token_file = token_file
                threading.Thread(target=door.serve_forever, daemon=True).start()
                print(f"Phone app (after `tailscale serve --bg http://127.0.0.1:{args.port + 1}`): https://{door.https_host}/", flush=True)
            except OSError as exc:
                print(f"HTTPS door on port {args.port + 1} not available: {exc}", flush=True)
    print(f"Monkey Brain Labz Command Center running at http://{args.host}:{args.port}", flush=True)
    if not args.no_core:
        core_watchdog()
    if allow_ts:
        print("Non-loopback bind active (Tailscale IP literals allowed); session login required for EVERY request.", flush=True)
        print(f"Private login link (open once per device, then it's cookie-based): http://{args.host}:{args.port}/?t={token}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Command Center...")
        server.server_close()


if __name__ == "__main__":
    main()
