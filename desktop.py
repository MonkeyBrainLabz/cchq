"""Monkey Brain Labz — Command Center OS Desktop App Launcher (.exe entry point).

Starts the local Command Center server on 127.0.0.1:8765 (or connects if already
running) and opens a clean native app window (no browser tabs/address bar).

Signed: (agy)
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
import webbrowser
from http.server import ThreadingHTTPServer

import server as cc_server

HOST = "127.0.0.1"
PORT = 8765
URL = f"http://{HOST}:{PORT}"


def port_is_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((host, port)) == 0


# Chromium browsers known by name: (install folder under Program Files or LOCALAPPDATA, exe, profile folder).
BROWSERS = {
    "chrome": (r"Google\Chrome\Application", "chrome.exe", r"Google\Chrome\User Data"),
    "edge": (r"Microsoft\Edge\Application", "msedge.exe", r"Microsoft\Edge\User Data"),
    "brave": (r"BraveSoftware\Brave-Browser\Application", "brave.exe", r"BraveSoftware\Brave-Browser\User Data"),
    "ego": (r"Citro Labs\ego lite\Application", "ego.exe", r"Citro Labs\ego lite\User Data"),
}


def browser_command(choice: str) -> list[str] | None:
    """The command that opens the dashboard as an app window, from config.json "browser":
    a name in BROWSERS or the full path to any Chromium browser. None = the system default browser
    (also when the setting is empty, not installed, or not Chromium, since --app is Chromium-only)."""
    choice = (choice or "").strip().strip('"')
    if not choice:
        return None
    if choice.lower() in BROWSERS:
        folder, name, data = BROWSERS[choice.lower()]
        local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), local):
            exe = os.path.join(root or "", folder, name)
            if root and os.path.isfile(exe):
                return [exe, f"--profile-directory={_last_used_profile(os.path.join(local, data))}", f"--app={URL}"]
        return None
    if os.path.isfile(choice) and "firefox" not in os.path.basename(choice).lower():
        return [choice, f"--app={URL}"]
    return None


def _last_used_profile(user_data: str) -> str:
    """The profile actually in use, so the dashboard shares its logins and extensions."""
    try:
        with open(os.path.join(user_data, "Local State"), encoding="utf-8") as f:
            return json.load(f)["profile"]["last_used"] or "Default"
    except (OSError, ValueError, KeyError, TypeError):
        return "Default"


def _browser_alive(exe: str) -> bool:
    """True while any process of this browser runs (Windows; False elsewhere or on error)."""
    if os.name != "nt":
        return False
    image = os.path.basename(exe)
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {image}", "/NH"], capture_output=True, text=True,
                             timeout=15, creationflags=0x08000000).stdout
        return image.lower() in out.lower()
    except (OSError, subprocess.SubprocessError):
        return False


def main() -> None:
    already_running = port_is_open(HOST, PORT)
    httpd = None
    if not already_running:
        httpd = cc_server.CommandCenterServer((HOST, PORT), cc_server.CommandCenterHandler, allow_tailscale=False)
        cc_server.core_watchdog()   # the command center owns the CCHQ engine: start it, keep it up
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        for _ in range(25):
            if port_is_open(HOST, PORT):
                break
            time.sleep(0.1)

    try:
        choice = str(cc_server.load_config().get("browser") or "")
    except (OSError, ValueError):
        choice = ""
    command = browser_command(choice)
    if command:
        # App window inside the user's normal profile: same logins, one taskbar icon.
        proc = subprocess.Popen(command)
        if httpd is not None:
            proc.wait()
            # With the browser already open the launch hands off to it and exits at once, so keep
            # serving until the browser itself is closed.
            while _browser_alive(command[0]):
                time.sleep(5)
            httpd.shutdown()
            httpd.server_close()
    else:
        webbrowser.open(URL)
        if httpd is not None:
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    main()
