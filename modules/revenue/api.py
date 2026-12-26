"""Revenue tracker: the example module. Data lives in revenue.json in the project folder (gitignored)."""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import secrets
import threading
import time
from http import HTTPStatus
from pathlib import Path


def _atomic_write_text(target: Path, text: str, keep_backup: bool = False) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if keep_backup and target.exists():
        target.with_suffix(target.suffix + ".bak").write_bytes(target.read_bytes())
    tmp = target.with_suffix(target.suffix + f".tmp.{secrets.token_hex(4)}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)


def _collapse_line(val: object) -> str:
    return re.sub(r"[\r\n]+", " ", str(val or "")).strip()

REVENUE_LOCK = threading.Lock()


def _load_revenue_unlocked(path: Path) -> dict:
    if not path.exists():
        default = {
            "currency": "USD",
            "monthlyTarget": 3000,
            "entries": [],
        }
        _atomic_write_text(path, json.dumps(default, indent=2) + "\n")
        return default
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("revenue.json must contain a JSON object")
    return data


def get_revenue_payload(path: Path) -> dict:
    with REVENUE_LOCK:
        return _load_revenue_unlocked(path)


def add_revenue_entry(path: Path, body: dict) -> dict:
    try:
        amount = float(body.get("amount", 0))
    except (TypeError, ValueError):
        return {"ok": False, "error": "Invalid amount"}
    if not (-1_000_000_000 < amount < 1_000_000_000):
        return {"ok": False, "error": "Amount out of range"}

    with REVENUE_LOCK:
        data = _load_revenue_unlocked(path)
        entry = {
            "id": f"{dt.datetime.now().strftime('%Y%m%d%H%M%S')}_{secrets.token_hex(3)}",
            "date": _collapse_line(body.get("date") or dt.datetime.now().strftime("%Y-%m-%d"))[:20],
            "source": _collapse_line(body.get("source", "General"))[:100] or "General",
            "note": _collapse_line(body.get("note", ""))[:300],
            "amount": round(amount, 2),
        }
        data.setdefault("entries", []).insert(0, entry)
        if "monthlyTarget" in body and body["monthlyTarget"]:
            try:
                mt = float(body["monthlyTarget"])
                if math.isfinite(mt) and 0 < mt < 1_000_000_000:
                    data["monthlyTarget"] = mt
            except (TypeError, ValueError):
                pass
        _atomic_write_text(path, json.dumps(data, indent=2) + "\n")
        return {"ok": True, "entry": entry, "data": data}


def _get(ctx, query):
    return HTTPStatus.OK, get_revenue_payload(ctx.data_root / "revenue.json")


def _post(ctx, body):
    return HTTPStatus.OK, add_revenue_entry(ctx.data_root / "revenue.json", body)


GET = {"entries": _get}
POST = {"entries": _post}
