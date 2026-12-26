#!/usr/bin/env python3
"""Control the CCHQ YT Music add-on from the command line (the chat and voice agents both use this).

Run with the tools venv (it has ytmusicapi):
    cchq/tools/.venv/Scripts/python.exe cchq/tools/ytm.py <command> [args]

Commands:
    play <query>       best matching song, then YT Music's autoplay radio keeps going
    video <query>      best matching music video
    album <query>      play a whole album
    playlist <query>   play a public playlist
    artist <query>     radio seeded from the artist's top song
    liked              play your Liked songs (uses the login inside the dashboard's YT Music)
    pause | resume | toggle | next | prev
    volume <0-100>
    open | close       show / hide the YT Music pane on the dashboard

Add --show to a play-type command to also bring the pane up on screen.
How it works: writes static/addons/ytmusic/cmd.json; the dashboard page polls it (~0.7 s) and runs anything new
and under 20 s old. Search needs no login (ytmusicapi, public search). Nothing is sent anywhere but YouTube.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

CMD = Path(__file__).resolve().parent.parent / "static" / "addons" / "ytmusic" / "cmd.json"
BASE = "https://music.youtube.com"
SIMPLE = {"pause", "toggle", "next", "prev", "open", "close"}


def write(payload: dict) -> None:
    payload = {"id": f"{time.time_ns()}", "ts": time.time(), **payload}
    tmp = CMD.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, CMD)


def names(item: dict) -> str:
    return ", ".join(a.get("name", "") for a in (item.get("artists") or []) if a.get("name"))


def resolve(kind: str, q: str) -> tuple[str, str]:
    from ytmusicapi import YTMusic
    yt = YTMusic()
    if kind in ("play", "video", "artist"):
        res = yt.search(q, filter="songs" if kind != "video" else "videos", limit=5)
        res = [r for r in res if r.get("videoId")]
        if not res:
            raise SystemExit(f"no {kind} match for: {q}")
        r = res[0]
        vid, label = r["videoId"], f"{r.get('title', '?')} — {names(r)}"
        if kind == "artist":
            return f"{BASE}/watch?v={vid}&list=RDAMVM{vid}", f"{names(r) or q} radio (from {r.get('title', '?')})"
        return f"{BASE}/watch?v={vid}", label
    if kind == "album":
        res = yt.search(q, filter="albums", limit=5)
        for r in res:
            if r.get("browseId"):
                alb = yt.get_album(r["browseId"])
                pid = alb.get("audioPlaylistId")
                if pid:
                    return f"{BASE}/watch?list={pid}", f"{alb.get('title', '?')} — {names(alb)} (album)"
        raise SystemExit(f"no album match for: {q}")
    if kind == "playlist":
        res = yt.search(q, filter="community_playlists", limit=5) or yt.search(q, filter="featured_playlists", limit=5)
        for r in res:
            pid = r.get("playlistId") or (r.get("browseId") or "").removeprefix("VL")
            if pid:
                return f"{BASE}/watch?list={pid}", f"{r.get('title', '?')} (playlist)"
        raise SystemExit(f"no playlist match for: {q}")
    raise SystemExit(f"unknown kind {kind}")


def main(argv: list[str]) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    show = "--show" in argv
    argv = [a for a in argv if a != "--show"]
    if not argv:
        raise SystemExit(__doc__)
    cmd, rest = argv[0].lower(), " ".join(argv[1:]).strip()
    if cmd in SIMPLE:
        write({"cmd": cmd})
        print(f"ok: {cmd}")
    elif cmd == "resume":
        write({"cmd": "play"})
        print("ok: resume")
    elif cmd == "volume":
        try:
            v = max(0, min(100, int(float(rest))))
        except ValueError:
            raise SystemExit("volume needs a number 0-100")
        write({"cmd": "volume", "value": v})
        print(f"ok: volume {v}")
    elif cmd == "liked":
        write({"cmd": "load", "url": f"{BASE}/watch?list=LM", "label": "Liked songs", "show": show})
        print("ok: playing Liked songs")
    elif cmd in ("play", "video", "album", "playlist", "artist"):
        if not rest:
            raise SystemExit(f"{cmd} needs a search query")
        url, label = resolve(cmd, rest)
        write({"cmd": "load", "url": url, "label": label, "show": show})
        print(f"ok: {label}\n{url}")
    else:
        raise SystemExit(f"unknown command: {cmd}\n\n{__doc__}")


if __name__ == "__main__":
    main(sys.argv[1:])
