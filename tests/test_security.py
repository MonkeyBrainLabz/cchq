"""Automated security & reliability tests for MBL Command Center OS.

Covers Round 1 peer review findings (B1-B4, W1-W8, N1).
Uses ephemeral ports and temp directories — never touches real config or vault.
"""
from __future__ import annotations

import os
import http.client
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server as cc  # noqa: E402


class CommandCenterSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="mbl_cc_test_"))
        self.vault = self.tmp / "vault"
        self.vault.mkdir()
        self.reviews = self.tmp / "reviews"
        self.reviews.mkdir()

        self.orig_config = cc.CONFIG_FILE
        self.orig_data = cc.DATA_ROOT
        cc.CONFIG_FILE = self.tmp / "config.json"
        cc.DATA_ROOT = self.tmp

        base_cfg = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        base_cfg["paths"]["vaultDir"] = str(self.vault)
        base_cfg["brand"]["captureTag"] = "(Owner)"
        base_cfg["paths"]["reviewQueueDir"] = str(self.reviews)
        cc.CONFIG_FILE.write_text(json.dumps(base_cfg, indent=2), encoding="utf-8")

        self.token = "test-secret-token-12345"
        self.httpd = cc.CommandCenterServer(("127.0.0.1", 0), cc.CommandCenterHandler, allow_tailscale=False, auth_token=self.token)
        self.port = self.httpd.server_port
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        cc.CONFIG_FILE = self.orig_config
        cc.DATA_ROOT = self.orig_data
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _req(self, method: str, path: str, body: bytes | str | None = None, headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = dict(headers or {})
        if "Host" not in hdrs:
            hdrs["Host"] = f"127.0.0.1:{self.port}"
        if isinstance(body, str):
            body = body.encode("utf-8")
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        conn.close()
        return resp.status, raw

    def test_b1_csrf_blocks_evil_origin_text_plain_and_missing_token(self) -> None:
        payload = json.dumps({"text": "evil", "category": "General"})
        # text/plain simple CORS POST -> 415
        st, _ = self._req("POST", "/api/capture", payload, {"Content-Type": "text/plain", "Origin": "http://evil.com", "X-MBL-Token": self.token})
        self.assertEqual(st, 415)
        # Evil Origin -> 403
        st, _ = self._req("POST", "/api/capture", payload, {"Content-Type": "application/json", "Origin": "http://evil.com", "X-MBL-Token": self.token})
        self.assertEqual(st, 403)
        # Missing token -> 403
        st, _ = self._req("POST", "/api/capture", payload, {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(st, 403)
        # Valid POST -> 200
        st, raw = self._req("POST", "/api/capture", payload, {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}", "X-MBL-Token": self.token})
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["ok"])

    def test_rejected_post_with_large_body_still_gets_a_clean_response(self) -> None:
        # Regression (2026-12-15): guards rejected before reading the body, so the socket closed with unread
        # data and Windows reset the connection (WinError 10053) instead of delivering the 403.
        big = json.dumps({"text": "x" * 1_500_000, "category": "General"})
        for _ in range(8):
            st, _ = self._req("POST", "/api/capture", big, {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"})
            self.assertEqual(st, 403)
            st, _ = self._req("POST", "/api/capture", big, {"Content-Type": "text/plain", "Origin": "http://evil.com"})
            self.assertEqual(st, 415)

    def test_r1_w4_default_port_origin_and_host_do_not_match_a_custom_port(self) -> None:
        payload = json.dumps({"text": "x", "category": "General"})
        st, _ = self._req("POST", "/api/capture", payload, {"Content-Type": "application/json", "Origin": "http://127.0.0.1", "X-MBL-Token": self.token})
        self.assertEqual(st, 403)
        st, _ = self._req("POST", "/api/capture", payload, {"Content-Type": "application/json", "Origin": "http://localhost", "X-MBL-Token": self.token})
        self.assertEqual(st, 403)
        st, _ = self._req("GET", "/api/config", headers={"Host": "127.0.0.1"})
        self.assertEqual(st, 403)
        st, _ = self._req("POST", "/api/capture", payload, {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}", "X-MBL-Token": self.token})
        self.assertEqual(st, 200)

    def test_b2_host_dns_rebinding_and_n1_ipv6_loopback(self) -> None:
        # 100.evil.com must always be rejected
        st, _ = self._req("GET", "/api/config", headers={"Host": f"100.evil.com:{self.port}"})
        self.assertEqual(st, 403)
        # Real Tailscale IP rejected when bound to loopback
        st, _ = self._req("GET", "/api/config", headers={"Host": f"100.64.1.2:{self.port}"})
        self.assertEqual(st, 403)
        # IPv6 loopback passes (N1)
        st, _ = self._req("GET", "/api/config", headers={"Host": f"[::1]:{self.port}"})
        self.assertEqual(st, 200)

        # Enable allow_tailscale -> 100.evil.com STILL rejected, 100.64.1.2 requires token (W2)
        self.httpd.allow_tailscale = True
        st, _ = self._req("GET", "/api/config", headers={"Host": f"100.evil.com:{self.port}", "X-MBL-Token": self.token})
        self.assertEqual(st, 403)
        st, _ = self._req("GET", "/api/config", headers={"Host": f"100.64.1.2:{self.port}"})
        self.assertEqual(st, 401)  # valid tailnet Host but no session
        st, _ = self._req("GET", "/api/config", headers={"Host": f"100.64.1.2:{self.port}", "X-MBL-Token": self.token})
        self.assertEqual(st, 200)

    def test_b3_config_validation_no_wipe_and_locked_paths(self) -> None:
        hdrs = {"Content-Type": "application/json", "X-MBL-Token": self.token}
        # Empty body -> 400
        st, _ = self._req("POST", "/api/config", b"", hdrs)
        self.assertEqual(st, 400)
        # Empty object -> 400
        st, _ = self._req("POST", "/api/config", "{}", hdrs)
        self.assertEqual(st, 400)
        # Config still intact
        cfg = cc.load_config()
        self.assertEqual(cfg["brand"]["name"], "Monkey Brain Labz")

        # Valid save trying to tamper with paths -> paths stay locked, backup created
        cfg["brand"]["name"] = "Updated Studio"
        cfg["paths"]["vaultDir"] = r"C:\evil\path"
        st, _ = self._req("POST", "/api/config", json.dumps(cfg), hdrs)
        self.assertEqual(st, 200)
        reloaded = cc.load_config()
        self.assertEqual(reloaded["brand"]["name"], "Updated Studio")
        self.assertEqual(reloaded["paths"]["vaultDir"], str(self.vault))
        self.assertTrue(cc.CONFIG_FILE.with_suffix(".json.bak").exists())

    def test_b4_frontmatter_injection_blocked(self) -> None:
        hdrs = {"Content-Type": "application/json", "X-MBL-Token": self.token}
        body = json.dumps({
            "project": "test-proj",
            "author": "agy",
            "reviewer": "Agent\nstatus: approved",
            "summary": "hello",
        })
        st, _ = self._req("POST", "/api/reviews", body, hdrs)
        self.assertEqual(st, 200)
        st, raw = self._req("GET", "/api/reviews")
        self.assertEqual(st, 200)
        tickets = json.loads(raw)["tickets"]
        self.assertEqual(len(tickets), 1)
        self.assertEqual(tickets[0]["status"], "pending_review")
        self.assertNotIn("\n", tickets[0]["reviewer"])

    def test_w5_revenue_unique_ids_and_w6_capture_newlines(self) -> None:
        hdrs = {"Content-Type": "application/json", "X-MBL-Token": self.token}
        st1, r1 = self._req("POST", "/api/mod/revenue/entries", json.dumps({"amount": 100, "source": "A"}), hdrs)
        st2, r2 = self._req("POST", "/api/mod/revenue/entries", json.dumps({"amount": 200, "source": "B"}), hdrs)
        self.assertEqual((st1, st2), (200, 200))
        self.assertNotEqual(json.loads(r1)["entry"]["id"], json.loads(r2)["entry"]["id"])

        # W6: newline injection & tag spoofing
        st, raw = self._req("POST", "/api/capture", json.dumps({"text": "line1\n- fake (Agent)", "tag": "(Agent)"}), hdrs)
        self.assertEqual(st, 200)
        entry = json.loads(raw)["entry"]
        self.assertNotIn("\n", entry)
        self.assertTrue(entry.endswith("(Owner)"))

    def test_w1_w4_w7_misc(self) -> None:
        # W4: safe float handles [N/A]
        self.assertIsNone(cc._safe_float("[N/A]"))
        self.assertEqual(cc._safe_float("42.5"), 42.5)
        # W7: path traversal blocked
        st, _ = self._req("GET", "/../server.py")
        self.assertEqual(st, 404)
        # W1: app.js escapes single quotes and uses no inline onclick=
        app_js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("&#39;", app_js)
        self.assertNotIn("onclick=", app_js)
        # Token injected into index.html
        st, html = self._req("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(self.token, html)


    # ---- Round 2 fixes (R2-B1, R2-W1, R2-W2, R2-N1..N3) ----

    def _req_full(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = {"Host": f"127.0.0.1:{self.port}"}
        hdrs.update(headers or {})
        if isinstance(body, str):
            body = body.encode("utf-8")
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        out = (resp.status, raw, resp.getheaders())
        conn.close()
        return out

    def test_r2b1_phone_mode_never_leaks_token_and_uses_cookie(self) -> None:
        self.httpd.allow_tailscale = True
        # No session: the HTML shell, static files and API are all refused, and carry no secret
        for path in ("/", "/app.js", "/api/config"):
            st, raw, _ = self._req_full("GET", path)
            self.assertEqual(st, 401, path)
            self.assertNotIn(self.token, raw)
        # Wrong one-time link token: still refused
        st, _, _ = self._req_full("GET", "/?t=wrong")
        self.assertEqual(st, 401)
        # Correct link: redirect + HttpOnly SameSite=Strict cookie, secret never in body
        st, raw, hdrs = self._req_full("GET", f"/?t={self.token}")
        self.assertEqual(st, 200)          # a page, not a 302: see _login_redirect
        self.assertNotIn(self.token, raw)
        cookie = [v for k, v in hdrs if k.lower() == "set-cookie"][0]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        jar = cookie.split(";", 1)[0]
        # With the cookie: shell loads (token NOT embedded), API works, same-origin POST works
        st, html, _ = self._req_full("GET", "/", headers={"Cookie": jar})
        self.assertEqual(st, 200)
        self.assertNotIn(self.token, html)
        st, _, _ = self._req_full("GET", "/api/config", headers={"Cookie": jar})
        self.assertEqual(st, 200)
        st, _, _ = self._req_full("POST", "/api/capture", json.dumps({"text": "hi"}),
                                  {"Cookie": jar, "Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(st, 200)
        # Cookie + evil Origin is still blocked (CSRF layer is independent of the cookie)
        st, _, _ = self._req_full("POST", "/api/capture", json.dumps({"text": "x"}),
                                  {"Cookie": jar, "Content-Type": "application/json", "Origin": "http://evil.com"})
        self.assertEqual(st, 403)
        # Forged cookie rejected
        st, _, _ = self._req_full("GET", "/api/config", headers={"Cookie": f"{cc.COOKIE_NAME}=forged"})
        self.assertEqual(st, 401)

    def test_r2w1_non_ascii_token_is_rejected_not_crashed(self) -> None:
        hdrs = {"Content-Type": "application/json", "X-MBL-Token": "café"}
        st, _, _ = self._req_full("POST", "/api/capture", "{}", hdrs)
        self.assertEqual(st, 403)

    def test_r2w2_nan_and_inf_monthly_target_ignored(self) -> None:
        hdrs = {"Content-Type": "application/json", "X-MBL-Token": self.token}
        for bad in ("nan", "inf", "-5", 1e99):
            st, _, _ = self._req_full("POST", "/api/mod/revenue/entries", json.dumps({"amount": 1, "source": "t", "monthlyTarget": bad}), hdrs)
            self.assertEqual(st, 200)
        st, raw, _ = self._req_full("GET", "/api/mod/revenue/entries")
        data = json.loads(raw)  # bare NaN/Infinity would still parse in Python, so check explicitly
        self.assertNotIn("NaN", raw)
        self.assertNotIn("Infinity", raw)
        self.assertEqual(data["monthlyTarget"], 3000)

    def test_r2n1_same_second_tickets_do_not_overwrite(self) -> None:
        hdrs = {"Content-Type": "application/json", "X-MBL-Token": self.token}
        for _ in range(3):
            st, _, _ = self._req_full("POST", "/api/reviews", json.dumps({"project": "dup"}), hdrs)
            self.assertEqual(st, 200)
        self.assertEqual(len(list(self.reviews.glob("*dup*.review.md"))), 3)

    def test_r2n2_n3_theme_validation_and_capture_tag_preserved(self) -> None:
        hdrs = {"Content-Type": "application/json", "X-MBL-Token": self.token}
        cfg = cc.load_config()
        cfg["theme"]["colors"]["bg"] = "url(http://evil.example/x)"
        st, _, _ = self._req_full("POST", "/api/config", json.dumps(cfg), hdrs)
        self.assertEqual(st, 400)
        # captureTag survives a Settings save
        raw = json.loads(cc.CONFIG_FILE.read_text(encoding="utf-8"))
        raw["brand"]["captureTag"] = "(Boss)"
        cc.CONFIG_FILE.write_text(json.dumps(raw), encoding="utf-8")
        cfg = cc.load_config()
        cfg["brand"]["name"] = "Renamed"
        st, _, _ = self._req_full("POST", "/api/config", json.dumps(cfg), hdrs)
        self.assertEqual(st, 200)
        self.assertEqual(cc.load_config()["brand"]["captureTag"], "(Boss)")


    def test_child_env_strips_pyinstaller_vars(self) -> None:
        import os
        os.environ["_PYI_APPLICATION_HOME_DIR"] = "C:/stale/_MEI123"
        os.environ["_MEIPASS2"] = "C:/stale/_MEI123"
        try:
            env = cc._clean_child_env()
        finally:
            os.environ.pop("_PYI_APPLICATION_HOME_DIR", None)
            os.environ.pop("_MEIPASS2", None)
        self.assertFalse([k for k in env if k.startswith("_PYI") or k.startswith("_MEIPASS")])
        self.assertIn("PATH", {k.upper() for k in env})


    def test_remote_ui_routes_phone_to_pin_gated_live_core(self) -> None:
        js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("IS_REMOTE", js)
        self.assertNotIn("/api/jos/", js)
        self.assertIn('tab === "agents" && AGENTS_SUBTAB === "live" && IS_REMOTE', js)

    def test_r2_retired_jos_relay_returns_404(self) -> None:
        st, _ = self._req("GET", "/api/jos/events")
        self.assertEqual(st, 404)
        st, _ = self._req("POST", "/api/jos/chat", json.dumps({"text": "hi"}),
                          {"Content-Type": "application/json", "X-MBL-Token": self.token})
        self.assertEqual(st, 404)


@unittest.skipUnless(sys.platform == "win32", "phone terminal tests drive real PowerShell")
class TerminalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="mbl_term_test_"))
        self.orig = (cc.TERM_AUDIT_PATH, cc.TERM_MAX_OUT, cc.TERM_TIMEOUT, cc.TERM_PIN_PATH, cc.TERM_PBKDF2_ITERS,
                     cc.TERM_UNLOCK_IDLE, cc.TERM_MAX_FAILS, cc.TERM_LOCKOUT)
        cc.TERM_AUDIT_PATH = self.tmp / "audit.log"
        cc.TERM_PIN_PATH = self.tmp / "pin.json"
        cc.TERM_PBKDF2_ITERS = 1000
        cc.TERM_UNLOCKED.clear()
        cc._TERM_AUTH.update({"fails": 0, "locked_until": 0.0})
        self.term_cookie = ""
        cc.TERM_RUNS.clear()
        self.token = "term-test-token-7777"
        self.srv = cc.CommandCenterServer(("127.0.0.1", 0), cc.CommandCenterHandler, allow_tailscale=True, auth_token=self.token)
        self.off = cc.CommandCenterServer(("127.0.0.1", 0), cc.CommandCenterHandler, allow_tailscale=True, auth_token=self.token, terminal_enabled=False)
        self.loop = cc.CommandCenterServer(("127.0.0.1", 0), cc.CommandCenterHandler, allow_tailscale=False, auth_token=self.token)
        for x in (self.srv, self.off, self.loop):
            threading.Thread(target=x.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        for r in list(cc.TERM_RUNS.values()):
            cc.term_kill(r, "stopped")
        for x in (self.srv, self.off, self.loop):
            x.shutdown(); x.server_close()
        (cc.TERM_AUDIT_PATH, cc.TERM_MAX_OUT, cc.TERM_TIMEOUT, cc.TERM_PIN_PATH, cc.TERM_PBKDF2_ITERS,
         cc.TERM_UNLOCK_IDLE, cc.TERM_MAX_FAILS, cc.TERM_LOCKOUT) = self.orig
        cc.TERM_UNLOCKED.clear()
        cc._TERM_AUTH.update({"fails": 0, "locked_until": 0.0})
        cc.TERM_RUNS.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _r(self, srv, method, path, body=None, auth=True, timeout=30, cookie=True):
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=timeout)
        h = {"Host": f"127.0.0.1:{srv.server_port}"}
        if auth:
            h["X-MBL-Token"] = self.token
        if cookie and self.term_cookie:
            h["Cookie"] = f"mbl_term={self.term_cookie}"
        if body is not None:
            h["Content-Type"] = "application/json"
            body = json.dumps(body)
        c.request(method, path, body, h)
        r = c.getresponse()
        data = r.read().decode("utf-8", "replace")
        self.last_headers = r.getheaders()
        c.close()
        return r.status, data

    def _grab_cookie(self):
        for k, v in self.last_headers:
            if k.lower() == "set-cookie" and v.startswith("mbl_term="):
                return v.split(";", 1)[0].split("=", 1)[1]
        return ""

    def _unlock(self):
        """Set a PIN if none is set, then unlock; stores the unlock cookie for later requests."""
        if cc._pin_record() is None:
            st, raw = self._r(self.srv, "POST", "/api/term/setpin", {"pin": "123456", "code": cc.pin_setup_code()})
        else:
            st, raw = self._r(self.srv, "POST", "/api/term/unlock", {"pin": "123456"})
        self.assertEqual(st, 200, raw)
        self.term_cookie = self._grab_cookie()
        self.assertTrue(self.term_cookie)

    def _run(self, cmd, cwd=None):
        if not self.term_cookie:
            self._unlock()
        st, raw = self._r(self.srv, "POST", "/api/term/run", {"cmd": cmd, "cwd": cwd or str(self.tmp)})
        self.assertEqual(st, 200, raw)
        return json.loads(raw)["id"]

    def _output(self, rid):
        st, raw = self._r(self.srv, "GET", f"/api/term/stream?id={rid}")
        self.assertEqual(st, 200)
        out, exit_info = "", None
        for frame in raw.split("\n\n"):
            lines = frame.split("\n")
            ev = next((l[6:].strip() for l in lines if l.startswith("event:")), None)
            data = next((l[5:].lstrip() for l in lines if l.startswith("data:")), None)
            if ev == "out":
                out += json.loads(data)
            elif ev == "exit":
                exit_info = json.loads(data)
        return out, exit_info

    def test_output_exit_code_cwd_and_audit(self) -> None:
        rid = self._run("Write-Output hello-term; (Get-Location).Path; exit 3")
        out, info = self._output(rid)
        self.assertIn("hello-term", out)
        self.assertIn(str(self.tmp), out)
        self.assertEqual(info["code"], 3)
        log = cc.TERM_AUDIT_PATH.read_text(encoding="utf-8")
        self.assertIn(f"START run={rid}", log)
        self.assertIn("hello-term", log)
        self.assertIn(f"END   run={rid}", log)

    def test_quoting_and_unicode_survive_encoding(self) -> None:
        rid = self._run("Write-Output 'it''s a \"quoted\" café'")
        out, _ = self._output(rid)
        self.assertIn("café", out)
        self.assertIn("quoted", out)

    def test_ansi_stripped_and_output_capped(self) -> None:
        rid = self._run("Write-Output ([char]27 + '[31mred-text')")
        out, _ = self._output(rid)
        self.assertIn("red-text", out)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("[31m", out)
        cc.TERM_MAX_OUT = 2000
        rid = self._run("1..400 | ForEach-Object { 'line-' + $_ + '-xxxxxxxxxx' }")
        out, info = self._output(rid)
        self.assertTrue(info["truncated"])
        self.assertLess(len(out), 2000 + 4096)

    def test_stop_kills_the_process_tree(self) -> None:
        rid = self._run("Start-Sleep 60")
        time.sleep(1.5)
        st, raw = self._r(self.srv, "POST", "/api/term/stop", {"id": rid})
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["stopped"])
        out, info = self._output(rid)
        self.assertEqual(info["status"], "stopped")

    def test_timeout_kills_run(self) -> None:
        cc.TERM_TIMEOUT = 2
        rid = self._run("Start-Sleep 60")
        out, info = self._output(rid)
        self.assertEqual(info["status"], "timeout")

    def test_concurrency_cap_and_validation(self) -> None:
        ids = [self._run("Start-Sleep 30") for _ in range(cc.TERM_MAX_CONCURRENT)]
        st, _ = self._r(self.srv, "POST", "/api/term/run", {"cmd": "echo 4th"})
        self.assertEqual(st, 429)
        for rid in ids:
            self._r(self.srv, "POST", "/api/term/stop", {"id": rid})
        for body in ({"cmd": ""}, {"cmd": "x" * (cc.TERM_MAX_CMD + 1)}, {"cmd": "echo hi", "cwd": str(self.tmp / "nope")}):
            st, _ = self._r(self.srv, "POST", "/api/term/run", body)
            self.assertEqual(st, 400, body)

    def test_pin_gate_locks_everything_until_unlocked(self) -> None:
        st, raw = self._r(self.srv, "GET", "/api/term/state")
        self.assertEqual(json.loads(raw), {"ok": True, "pinSet": False, "unlocked": False})
        # no PIN yet: terminal endpoints are locked
        for m, p, b in (("POST", "/api/term/run", {"cmd": "hostname"}), ("GET", "/api/term/runs", None),
                        ("GET", "/api/term/stream?id=abc", None), ("POST", "/api/term/stop", {"id": "abc"})):
            st, raw = self._r(self.srv, m, p, b)
            self.assertEqual(st, 403, p)
            self.assertTrue(json.loads(raw)["locked"], p)
        # bad PIN formats rejected
        for bad in ("123", "1234567890123", "12ab56", "", None, 123456):
            st, _ = self._r(self.srv, "POST", "/api/term/setpin", {"pin": bad, "code": cc.pin_setup_code()})
            self.assertEqual(st, 400, repr(bad))
        st, _ = self._r(self.srv, "POST", "/api/term/setpin", {"pin": "246810", "code": cc.pin_setup_code()})
        self.assertEqual(st, 200)
        self.term_cookie = self._grab_cookie()
        stored = cc._term_pin_path().read_text(encoding="utf-8")
        self.assertNotIn("246810", stored)          # only a salted hash on disk
        self.assertIn("hash", stored)
        # PIN can't be re-set by someone who is already logged in
        st, _ = self._r(self.srv, "POST", "/api/term/setpin", {"pin": "999999", "code": cc.pin_setup_code()}, cookie=False)
        self.assertEqual(st, 409)
        # the unlock cookie is HttpOnly + SameSite=Strict + path-scoped
        hdr = [v for k, v in self.last_headers if k.lower() == "set-cookie"]
        st, _ = self._r(self.srv, "POST", "/api/term/lock", {})
        self.assertEqual(st, 200)
        st, _ = self._r(self.srv, "GET", "/api/term/runs")           # cookie now dead
        self.assertEqual(st, 403)

    def test_pin_cookie_flags_and_lock_unlock_cycle(self) -> None:
        st, _ = self._r(self.srv, "POST", "/api/term/setpin", {"pin": "246810", "code": cc.pin_setup_code()})
        ck = [v for k, v in self.last_headers if k.lower() == "set-cookie"][0]
        self.assertIn("HttpOnly", ck)
        self.assertIn("SameSite=Strict", ck)
        self.assertIn("Path=/;", ck)
        self.term_cookie = self._grab_cookie()
        st, raw = self._r(self.srv, "GET", "/api/term/runs")
        self.assertEqual(st, 200)
        self._r(self.srv, "POST", "/api/term/lock", {})
        st, _ = self._r(self.srv, "POST", "/api/term/unlock", {"pin": "246810"}, cookie=False)
        self.assertEqual(st, 200)
        self.term_cookie = self._grab_cookie()
        st, _ = self._r(self.srv, "GET", "/api/term/runs")
        self.assertEqual(st, 200)

    def test_wrong_pin_lockout(self) -> None:
        self._unlock()  # PIN 123456
        self.term_cookie = ""
        cc.TERM_MAX_FAILS = 3
        for left in (2, 1):
            st, raw = self._r(self.srv, "POST", "/api/term/unlock", {"pin": "000000"})
            self.assertEqual(st, 403)
            self.assertEqual(json.loads(raw)["left"], left)
        st, raw = self._r(self.srv, "POST", "/api/term/unlock", {"pin": "000000"})
        self.assertEqual(st, 429)
        # even the RIGHT pin is refused while locked out
        st, _ = self._r(self.srv, "POST", "/api/term/unlock", {"pin": "123456"})
        self.assertEqual(st, 429)
        cc._TERM_AUTH["locked_until"] = 0   # lockout elapsed
        st, _ = self._r(self.srv, "POST", "/api/term/unlock", {"pin": "123456"})
        self.assertEqual(st, 200)

    def test_unlock_expires_after_idle_and_change_pin(self) -> None:
        self._unlock()
        st, _ = self._r(self.srv, "GET", "/api/term/runs")
        self.assertEqual(st, 200)
        cc.TERM_UNLOCKED[self.term_cookie] = time.time() - 1       # idle window passed
        st, _ = self._r(self.srv, "GET", "/api/term/runs")
        self.assertEqual(st, 403)
        self._unlock()
        st, _ = self._r(self.srv, "POST", "/api/term/changepin", {"old": "000000", "new": "654321"})
        self.assertEqual(st, 403)
        st, _ = self._r(self.srv, "POST", "/api/term/changepin", {"old": "123456", "new": "65"})
        self.assertEqual(st, 400)
        st, _ = self._r(self.srv, "POST", "/api/term/changepin", {"old": "123456", "new": "654321"})
        self.assertEqual(st, 200)
        self.assertTrue(cc._pin_matches("654321"))
        self.assertFalse(cc._pin_matches("123456"))

    def test_pin_routes_are_remote_only(self) -> None:
        st, _ = self._r(self.loop, "POST", "/api/term/setpin", {"pin": "123456", "code": cc.pin_setup_code()})
        self.assertEqual(st, 403)
        self.assertIsNone(cc._pin_record())

    def test_gates_auth_loopback_and_kill_switch(self) -> None:
        st, _ = self._r(self.srv, "POST", "/api/term/run", {"cmd": "echo x"}, auth=False)
        self.assertIn(st, (401, 403))
        st, _ = self._r(self.srv, "GET", "/api/term/runs", auth=False)
        self.assertEqual(st, 401)
        self._unlock()
        st, _ = self._r(self.loop, "POST", "/api/term/run", {"cmd": "echo x"})
        self.assertEqual(st, 403)
        st, _ = self._r(self.off, "POST", "/api/term/run", {"cmd": "echo x"})
        self.assertEqual(st, 403)
        st, _ = self._r(self.off, "GET", "/api/term/runs")
        self.assertEqual(st, 403)
        self.assertEqual(len(cc.TERM_RUNS), 0)
        st, raw = self._r(self.srv, "GET", "/api/term/runs")
        self.assertEqual(st, 200)


    # ---- Round-1 (2026-12-16 review) regressions: B1, B2, B3, W2, N2 ----
    def test_r1_b1_state_polls_do_not_slide_idle_and_absolute_cap(self) -> None:
        self._unlock()
        soon = time.time() + 10
        cc.TERM_UNLOCKED[self.term_cookie] = soon
        st, raw = self._r(self.srv, "GET", "/api/term/state")
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["unlocked"])
        self.assertAlmostEqual(cc.TERM_UNLOCKED[self.term_cookie], soon, delta=0.01)   # a poll must not extend the window
        st, _ = self._r(self.srv, "GET", "/api/term/runs")                              # a real user action still slides it
        self.assertEqual(st, 200)
        self.assertGreater(cc.TERM_UNLOCKED[self.term_cookie], soon + 100)
        # hard cap: even constant activity can't keep one unlock alive past TERM_ABS_MAX
        cc.TERM_BORN[self.term_cookie] = time.time() - cc.TERM_ABS_MAX - 1
        st, _ = self._r(self.srv, "GET", "/api/term/runs")
        self.assertEqual(st, 403)

    def test_r1_b2_concurrent_wrong_pins_cannot_beat_the_lockout(self) -> None:
        self._unlock()
        real = cc._pin_matches
        cc._pin_matches = lambda pin: (time.sleep(0.25), False)[1]    # widen the old race window
        try:
            codes = []
            def hit():
                codes.append(self._r(self.srv, "POST", "/api/term/unlock", {"pin": "000000"})[0])
            ts = [threading.Thread(target=hit) for _ in range(12)]
            [t.start() for t in ts]; [t.join() for t in ts]
        finally:
            cc._pin_matches = real
        self.assertLessEqual(codes.count(403), cc.TERM_MAX_FAILS - 1 + 0, codes)   # attempts 1..4 say "wrong"; the 5th trips the lock (429)
        self.assertGreaterEqual(codes.count(429), len(codes) - cc.TERM_MAX_FAILS + 1, codes)

    def test_r1_b3_no_terminal_switch_keeps_pin_routes_but_blocks_runner(self) -> None:
        st, _ = self._r(self.off, "GET", "/api/term/state")
        self.assertEqual(st, 200)
        st, raw = self._r(self.off, "POST", "/api/term/setpin", {"pin": "123456", "code": cc.pin_setup_code()})
        self.assertEqual(st, 200, raw)
        cookie = self._grab_cookie()
        self.assertTrue(cookie)
        self.term_cookie = cookie
        st, _ = self._r(self.off, "POST", "/api/term/unlock", {"pin": "123456"})
        self.assertEqual(st, 200)
        for method, path, body in (("POST", "/api/term/run", {"cmd": "echo x"}), ("GET", "/api/term/runs", None),
                                   ("GET", "/api/term/stream?id=x", None), ("POST", "/api/term/stop", {"id": "x"})):
            st, _ = self._r(self.off, method, path, body)
            self.assertEqual(st, 403, path)
        self.assertEqual(len(cc.TERM_RUNS), 0)

    def test_r1_w2_changing_the_pin_revokes_other_unlocked_sessions(self) -> None:
        self._unlock()
        first = self.term_cookie
        st, _ = self._r(self.srv, "POST", "/api/term/unlock", {"pin": "123456"})
        second = self._grab_cookie()
        self.assertNotEqual(first, second)
        self.term_cookie = first
        st, raw = self._r(self.srv, "POST", "/api/term/changepin", {"old": "123456", "new": "654321"})
        self.assertEqual(st, 200, raw)
        fresh = self._grab_cookie()
        self.assertTrue(fresh)                                       # the caller gets a fresh unlock
        self.term_cookie = second
        st, _ = self._r(self.srv, "GET", "/api/term/runs")
        self.assertEqual(st, 403)                                    # the other session is locked out
        self.term_cookie = fresh
        st, _ = self._r(self.srv, "GET", "/api/term/runs")
        self.assertEqual(st, 200)

    def test_r1_n2_lockout_message_minutes_are_not_off_by_one(self) -> None:
        self._unlock()
        cc.TERM_MAX_FAILS = 1
        st, raw = self._r(self.srv, "POST", "/api/term/unlock", {"pin": "000000"})
        self.assertEqual(st, 429)
        st, raw = self._r(self.srv, "POST", "/api/term/unlock", {"pin": "000000"})
        self.assertIn("15 min", json.loads(raw)["error"])

    def test_r1_n3_run_eviction_skips_a_still_running_oldest(self) -> None:
        class R:
            def __init__(self, code): self.code = code
        cc.TERM_RUNS.clear()
        cc.TERM_RUNS["a"] = R(None)                                   # oldest, still running
        for i in range(cc.TERM_MAX_RUNS + 2):
            cc.TERM_RUNS[f"d{i}"] = R(0)
        try:
            cc._term_evict_runs()
            self.assertLessEqual(len(cc.TERM_RUNS), cc.TERM_MAX_RUNS)
            self.assertIn("a", cc.TERM_RUNS)
        finally:
            cc.TERM_RUNS.clear()

    def test_r2_n1_lock_clears_term_born_entry(self) -> None:
        self._unlock()
        tok = self.term_cookie
        self.assertIn(tok, cc.TERM_BORN)
        st, _ = self._r(self.srv, "POST", "/api/term/lock", {})
        self.assertEqual(st, 200)
        self.assertNotIn(tok, cc.TERM_UNLOCKED)
        self.assertNotIn(tok, cc.TERM_BORN)


class HttpsNameTests(unittest.TestCase):
    """The phone app reaches phone mode through `tailscale serve`, under this PC's own ts.net name."""

    def setUp(self) -> None:
        self.srv = cc.CommandCenterServer(("127.0.0.1", 0), cc.CommandCenterHandler, allow_tailscale=True, auth_token="t")
        self.srv.https_host = "cchq.tail0000.ts.net"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.srv.shutdown(); self.srv.server_close()

    def _get(self, host: str, path: str = "/manifest.webmanifest", auth: bool = True):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
        c.request("GET", path, headers={"Host": host, **({"X-MBL-Token": "t"} if auth else {})})
        r = c.getresponse(); r.read(); c.close()
        return r.status

    def test_own_name_is_served_and_still_needs_login(self) -> None:
        self.assertEqual(self._get("cchq.tail0000.ts.net"), 200)
        self.assertEqual(self._get("cchq.tail0000.ts.net", auth=False), 401)

    def test_app_launch_steps_in_once_and_then_still_needs_the_cookie(self) -> None:
        for site, status, moves in (("cross-site", 200, True), ("same-origin", 401, False)):
            c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
            c.request("GET", "/", headers={"Host": "cchq.tail0000.ts.net", "Sec-Fetch-Site": site})
            r = c.getresponse(); body = r.read(); c.close()
            self.assertEqual((r.status, b"http-equiv" in body, r.getheader("Set-Cookie")), (status, moves, None), site)

    def test_other_names_and_ports_are_refused(self) -> None:
        self.assertEqual(self._get("evil.tail0000.ts.net"), 403)
        self.assertEqual(self._get("cchq.tail0000.ts.net:81"), 403)

    def test_post_origin_must_be_https_on_that_name(self) -> None:
        for origin, ok in (("https://cchq.tail0000.ts.net", True), ("http://cchq.tail0000.ts.net", False),
                           ("https://evil.tail0000.ts.net", False)):
            c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
            c.request("POST", "/api/nothing", "{}", {"Host": "cchq.tail0000.ts.net", "Origin": origin,
                                                    "Content-Type": "application/json", "X-MBL-Token": "t"})
            r = c.getresponse(); r.read(); c.close()
            self.assertEqual(r.status != 403, ok, origin)


class AuditFixTests(unittest.TestCase):
    """Regressions for the 2026 security audit."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.orig = cc.TERM_PIN_PATH
        cc.TERM_PIN_PATH = self.tmp / "pin.json"
        self.srv = cc.CommandCenterServer(("127.0.0.1", 0), cc.CommandCenterHandler, auth_token="t")
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.srv.shutdown(); self.srv.server_close()
        cc.TERM_PIN_PATH = self.orig
        cc.TERM_UNLOCKED.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_first_pin_needs_the_code_from_the_pc(self) -> None:
        for code in (None, "", "00000000"):
            st = cc.term_pin_route("/api/term/setpin", {"pin": "123456", "code": code}, "")[0]
            self.assertEqual(st, 403, code)
        self.assertEqual(cc.term_pin_route("/api/term/setpin", {"pin": "123456", "code": cc.pin_setup_code()}, "")[0], 200)

    def test_unc_and_drive_paths_are_refused(self) -> None:
        for p in ("/%5C%5Cattacker%5Cshare%5Cx", "/C:/Windows/win.ini", "/..%5Cserver.py"):
            c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
            c.request("GET", p)
            r = c.getresponse(); r.read(); c.close()
            self.assertEqual(r.status, 404, p)

    def test_deleting_the_token_file_revokes(self) -> None:
        f = self.tmp / "token.txt"
        f.write_text("a" * 40, encoding="utf-8")
        handler = cc.CommandCenterHandler.__new__(cc.CommandCenterHandler)
        handler.server = mock.Mock(auth_token="a" * 40, token_file=f)
        self.assertTrue(handler._token_ok("a" * 40))
        f.unlink()
        self.assertFalse(handler._token_ok("a" * 40))


class LocalLoginTests(unittest.TestCase):
    """The PC's own dashboard: other accounts and sandboxed programs on the machine get nothing without the login."""

    def setUp(self) -> None:
        self.srv = cc.CommandCenterServer(("127.0.0.1", 0), cc.CommandCenterHandler, auth_token="k" * 40)
        self.srv.require_login = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.srv.shutdown(); self.srv.server_close()

    def _get(self, path, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
        c.request("GET", path, headers=headers or {})
        r = c.getresponse(); body = r.read(); c.close()
        return r, body

    def test_nothing_without_the_login(self) -> None:
        for path in ("/", "/api/config", "/api/priorities", "/core/"):
            r, body = self._get(path)
            self.assertEqual(r.status, 401, path)
            self.assertNotIn(b"k" * 40, body)

    def test_sign_in_link_gives_a_cookie_that_works(self) -> None:
        r, _ = self._get("/?t=" + "k" * 40)
        jar = r.getheader("Set-Cookie").split(";", 1)[0]
        self.assertEqual(self._get("/api/config", {"Cookie": jar})[0].status, 200)

    def test_identity_proof_and_no_framing_or_cross_site_reads(self) -> None:
        r, body = self._get("/api/identify?n=abc")
        self.assertEqual(json.loads(body)["mac"], cc.identity_mac("cc", "abc"))
        self.assertIn("frame-ancestors", r.getheader("Content-Security-Policy"))
        r, _ = self._get("/api/config", {"Sec-Fetch-Site": "cross-site", "X-MBL-Token": "k" * 40})
        self.assertEqual(r.status, 403)


class ImpostorEngineTests(unittest.TestCase):
    """Something else holding the engine port is not treated as the Live Core."""

    def test_no_proof_means_not_online(self) -> None:
        class Impostor(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                raw = b'{"mac": "nope"}'
                self.send_response(200); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Impostor)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        with mock.patch.object(cc, "JOS_PORT", srv.server_port):
            self.assertFalse(cc.core_is_genuine())
            self.assertFalse(cc.cchq_status()["online"])


class FakeCore(BaseHTTPRequestHandler):
    """Stand-in for the CCHQ engine behind /core."""
    seen: list = []

    def log_message(self, *a):
        pass

    def _record(self, body=b""):
        FakeCore.seen.append({"method": self.command, "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})

    def do_GET(self):
        if self.path.startswith("/api/identify?n="):
            raw = json.dumps({"mac": cc.identity_mac("engine", self.path.split("=", 1)[1])}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw); return
        self._record()
        if self.path.startswith("/api/events"):
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
            for i in range(3):
                self.wfile.write(f"event: entry\ndata: {{\"n\": {i}}}\n\n".encode()); self.wfile.flush()
            return
        if self.path == "/static":
            self.send_response(307); self.send_header("Location", "/static/"); self.send_header("Content-Length", "0"); self.end_headers(); return
        body = b"<html>core page __BASE__</html>" if self.path == "/" else b"ok:" + self.path.encode()
        self.send_response(200); self.send_header("Content-Type", "text/html"); self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie", "engine=secret"); self.end_headers(); self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(n)
        self._record(body)
        out = json.dumps({"ok": True, "len": len(body)}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out)))
        self.end_headers(); self.wfile.write(out)


class CoreProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        FakeCore.seen = []
        self.eng = ThreadingHTTPServer(("127.0.0.1", 0), FakeCore)
        threading.Thread(target=self.eng.serve_forever, daemon=True).start()
        self.orig_port = cc.JOS_PORT
        cc.JOS_PORT = self.eng.server_port
        self.tmp = Path(tempfile.mkdtemp(prefix="mbl_core_test_"))
        self.pin_orig = (cc.TERM_PIN_PATH, cc.TERM_PBKDF2_ITERS, cc.TERM_AUDIT_PATH)
        cc.TERM_PIN_PATH, cc.TERM_PBKDF2_ITERS, cc.TERM_AUDIT_PATH = self.tmp / "pin.json", 1000, self.tmp / "a.log"
        cc.TERM_UNLOCKED.clear()
        self.token = "core-test-token-5555"
        self.remote = cc.CommandCenterServer(("127.0.0.1", 0), cc.CommandCenterHandler, allow_tailscale=True, auth_token=self.token)
        self.local = cc.CommandCenterServer(("127.0.0.1", 0), cc.CommandCenterHandler, allow_tailscale=False, auth_token=self.token)
        for x in (self.remote, self.local):
            threading.Thread(target=x.serve_forever, daemon=True).start()
        self.cookie = ""

    def tearDown(self) -> None:
        for x in (self.remote, self.local, self.eng):
            x.shutdown(); x.server_close()
        cc.JOS_PORT = self.orig_port
        cc.TERM_PIN_PATH, cc.TERM_PBKDF2_ITERS, cc.TERM_AUDIT_PATH = self.pin_orig
        cc.TERM_UNLOCKED.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _r(self, srv, method, path, body=None, headers=None, raw=None):
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
        h = {"Host": f"127.0.0.1:{srv.server_port}"}
        h.update(headers or {})
        if body is not None:
            h.setdefault("Content-Type", "application/json")
            body = json.dumps(body) if raw is None else raw
        c.request(method, path, body, h)
        r = c.getresponse()
        data = r.read()
        out = (r.status, data, dict(r.getheaders()))
        c.close()
        return out

    def _unlock_remote(self):
        st, _, hd = self._r(self.remote, "POST", "/api/term/setpin", {"pin": "123456", "code": cc.pin_setup_code()}, {"X-MBL-Token": self.token})
        self.assertEqual(st, 200)
        self.cookie = hd["Set-Cookie"].split(";", 1)[0]

    def test_loopback_proxies_page_api_and_sse_without_pin(self) -> None:
        st, data, hd = self._r(self.local, "GET", "/core/")
        self.assertEqual(st, 200)
        self.assertIn(b"core page", data)
        seen = FakeCore.seen[-1]
        self.assertEqual(seen["path"], "/")
        self.assertEqual(seen["headers"]["x-forwarded-prefix"], "/core")
        self.assertNotIn("cookie", seen["headers"])
        self.assertNotIn("set-cookie", {k.lower() for k in hd})            # engine cookies never reach the browser
        st, data, _ = self._r(self.local, "GET", "/core/api/ping?x=1")
        self.assertEqual(data, b"ok:/api/ping?x=1")
        st, data, _ = self._r(self.local, "GET", "/core/api/events?token=T")
        self.assertEqual(data.decode().count("event: entry"), 3)           # SSE streamed through
        st, data, _ = self._r(self.local, "GET", "/core")                  # bare /core redirects to /core/
        self.assertEqual(st, 302)

    def test_post_forwarding_big_body_headers_and_guards(self) -> None:
        big = "x" * 3_000_000
        st, data, _ = self._r(self.local, "POST", "/core/api/chat", {"text": big}, {"X-JOS-Token": "ENGINE-TOK", "Cookie": "a=b", "Origin": f"http://127.0.0.1:{self.local.server_port}"})
        self.assertEqual(st, 200)
        self.assertGreater(json.loads(data)["len"], 3_000_000)
        seen = FakeCore.seen[-1]
        self.assertEqual(seen["headers"]["x-jos-token"], "ENGINE-TOK")
        self.assertNotIn("cookie", seen["headers"])
        self.assertNotIn("origin", seen["headers"])
        # loopback POST without the engine token, with an evil Origin, or as text/plain: refused before the engine
        before = len(FakeCore.seen)
        st, _, _ = self._r(self.local, "POST", "/core/api/chat", {"text": "x"})
        self.assertEqual(st, 403)
        st, _, _ = self._r(self.local, "POST", "/core/api/chat", {"text": "x"}, {"X-JOS-Token": "T", "Origin": "http://evil.com"})
        self.assertEqual(st, 403)
        st, _, _ = self._r(self.local, "POST", "/core/api/chat", {"text": "x"}, {"X-JOS-Token": "T", "Content-Type": "text/plain"})
        self.assertEqual(st, 415)
        self.assertEqual(len(FakeCore.seen), before)

    def test_remote_core_needs_login_and_pin(self) -> None:
        st, _, _ = self._r(self.remote, "GET", "/core/")
        self.assertEqual(st, 401)                                          # no login at all
        st, data, _ = self._r(self.remote, "GET", "/core/", headers={"X-MBL-Token": self.token})
        self.assertEqual(st, 403)                                          # logged in, PIN not unlocked
        self.assertTrue(json.loads(data)["locked"])
        st, _, _ = self._r(self.remote, "POST", "/core/api/chat", {"text": "run it"}, {"X-MBL-Token": self.token, "X-JOS-Token": "T"})
        self.assertEqual(st, 403)
        self.assertEqual(FakeCore.seen, [])                                # nothing reached the engine
        self._unlock_remote()
        st, data, _ = self._r(self.remote, "GET", "/core/", headers={"X-MBL-Token": self.token, "Cookie": self.cookie})
        self.assertEqual(st, 200)
        st, data, _ = self._r(self.remote, "POST", "/core/api/chat", {"text": "now ok"}, {"X-MBL-Token": self.token, "Cookie": self.cookie, "X-JOS-Token": "T"})
        self.assertEqual(st, 200)

    def test_path_safety_redirect_rewrite_and_offline(self) -> None:
        for bad in ("/core/../server.py", "/core/a/../../b", "/core//evil.com/x"):
            st, _, _ = self._r(self.local, "GET", bad)
            self.assertIn(st, (400, 404), bad)
        self.assertEqual([x for x in FakeCore.seen if "server.py" in x["path"]], [])
        st, _, hd = self._r(self.local, "GET", "/core/static")
        self.assertEqual(st, 307)
        self.assertEqual(hd["Location"], "/core/static/")                   # redirects keep the prefix
        cc.JOS_PORT = 1
        st, data, _ = self._r(self.local, "GET", "/core/")
        self.assertEqual(st, 502)
        st, data, _ = self._r(self.local, "GET", "/api/cchq/status")
        self.assertEqual({k: json.loads(data)[k] for k in ("online", "url")}, {"online": False, "url": "/core/"})


    # ---- Round-1 (2026-12-16 review) regressions: B1 (core), B3 (core), W1, W6, N4 ----
    def test_r1_b1_core_reads_do_not_slide_idle_but_posts_do(self) -> None:
        self._unlock_remote()
        tok = self.cookie.split("=", 1)[1]
        soon = time.time() + 10
        cc.TERM_UNLOCKED[tok] = soon
        h = {"X-MBL-Token": self.token, "Cookie": self.cookie}
        st, _, _ = self._r(self.remote, "GET", "/core/static/addons/ytmusic/cmd.json?t=1", headers=h)
        self.assertEqual(st, 200)
        self.assertAlmostEqual(cc.TERM_UNLOCKED[tok], soon, delta=0.01)      # the 0.7 s poll must not keep the PIN alive
        st, _, _ = self._r(self.remote, "POST", "/core/api/chat", {"text": "hi"}, h)
        self.assertEqual(st, 200)
        self.assertGreater(cc.TERM_UNLOCKED[tok], soon + 100)                # a real action does

    def test_r1_b3_core_works_under_no_terminal(self) -> None:
        noterm = cc.CommandCenterServer(("127.0.0.1", 0), cc.CommandCenterHandler, allow_tailscale=True,
                                        auth_token=self.token, terminal_enabled=False)
        threading.Thread(target=noterm.serve_forever, daemon=True).start()
        try:
            h = {"X-MBL-Token": self.token}
            st, _, hd = self._r(noterm, "POST", "/api/term/setpin", {"pin": "123456", "code": cc.pin_setup_code()}, h)
            self.assertEqual(st, 200)
            ck = hd["Set-Cookie"].split(";", 1)[0]
            st, data, _ = self._r(noterm, "GET", "/core/", headers={**h, "Cookie": ck})
            self.assertEqual(st, 200)
            self.assertIn(b"core page", data)
            st, _, _ = self._r(noterm, "POST", "/api/term/run", {"cmd": "echo x"}, {**h, "Cookie": ck})
            self.assertEqual(st, 403)
        finally:
            noterm.shutdown(); noterm.server_close()

    def test_r1_w1_encoded_traversal_and_mangled_prefix_never_reach_the_engine(self) -> None:
        self._unlock_remote()
        h = {"X-MBL-Token": self.token, "Cookie": self.cookie}
        before = len(FakeCore.seen)
        for path in ("/core/%2e%2e/secret", "/core/%2E%2E/secret", "/core/a%5cb", "/core/a%2fb", "/core/a%00b", "/core//evil"):
            st, _, _ = self._r(self.remote, "GET", path, headers=h)
            self.assertEqual(st, 400, path)
        st, _, _ = self._r(self.remote, "GET", "/%63ore/api/ping", headers=h)
        self.assertNotEqual(st, 200)
        self.assertEqual(len(FakeCore.seen), before)
        st, data, _ = self._r(self.remote, "GET", "/core/api/ping?x=1", headers=h)   # normal paths still work
        self.assertEqual(st, 200)

    def test_r1_w6_rejected_large_core_posts_get_a_clean_response_and_limit_fits_images(self) -> None:
        self.assertGreaterEqual(cc.CORE_MAX_BODY, 45_000_000)               # 6 images x 7 MB base64 in the engine
        big = {"text": "x" * 2_000_000}
        for _ in range(6):                                                   # PIN still locked
            st, _, _ = self._r(self.remote, "POST", "/core/api/chat", big, {"X-MBL-Token": self.token})
            self.assertEqual(st, 403)
        self._unlock_remote()
        h = {"X-MBL-Token": self.token, "Cookie": self.cookie}
        for _ in range(6):                                                   # unknown endpoint, body never parsed
            st, _, _ = self._r(self.remote, "POST", "/api/nope", big, h)
            self.assertEqual(st, 400)                                        # over the 2 MB JSON limit: clean 400, not a reset

    def test_engines_from_the_phone_need_the_pin(self) -> None:
        add = {"action": "add", "label": "x"}
        head = {"X-JOS-Token": "x", "X-MBL-Token": self.token}
        st, _, _ = self._r(self.remote, "POST", "/core/api/engines", add, head)
        self.assertIn(st, (401, 403), "locked phone")
        st, _, hd = self._r(self.remote, "POST", "/api/term/setpin", {"pin": "123456", "code": cc.pin_setup_code()}, {"X-MBL-Token": self.token})
        self.assertEqual(st, 200)
        head["Cookie"] = next(v for k, v in hd.items() if k.lower() == "set-cookie").split(";")[0]
        for body in (add, {"action": "models"}, {"action": "remove", "id": "x"}):
            st, _, _ = self._r(self.remote, "POST", "/core/api/engines", body, head)
            self.assertEqual(st, 200, body)

    def test_r1_n4_start_cchq_needs_the_pin_in_remote_mode(self) -> None:
        orig = cc.start_cchq
        cc.start_cchq = lambda cfg: {"ok": True}
        try:
            st, _, _ = self._r(self.remote, "POST", "/api/cchq/start", {}, {"X-MBL-Token": self.token})
            self.assertEqual(st, 403)
            self._unlock_remote()
            st, _, _ = self._r(self.remote, "POST", "/api/cchq/start", {}, {"X-MBL-Token": self.token, "Cookie": self.cookie})
            self.assertEqual(st, 200)
        finally:
            cc.start_cchq = orig

    def test_r1_w5_engine_guard_and_config_loader_fixes_present(self) -> None:
        src = (ROOT / "core" / "server.py").read_text(encoding="utf-8")
        self.assertTrue('read_text(encoding="utf-8-sig")' in src, "core/server.py load_cfg must read BOM-safe")
        self.assertTrue('secrets.compare_digest(tok.encode("utf-8"), TOKEN.encode("utf-8"))' in src, "core/server.py guard must compare bytes")


class CoreWatchdogTests(unittest.TestCase):
    def test_ensure_starts_only_when_offline_and_respects_cooldown(self) -> None:
        calls = []
        orig = (cc.start_cchq, cc.cchq_status, cc.load_config)
        cc.start_cchq = lambda cfg: calls.append(1) or {"ok": True}
        cc.load_config = lambda: {}
        try:
            state: dict = {}
            cc.cchq_status = lambda: {"online": True, "url": "/core/"}
            self.assertFalse(cc.core_ensure(state))
            self.assertEqual(calls, [])                         # running: never touched
            cc.cchq_status = lambda: {"online": False, "url": "/core/"}
            self.assertTrue(cc.core_ensure(state))
            self.assertEqual(len(calls), 1)                     # down: started
            self.assertFalse(cc.core_ensure(state))
            self.assertEqual(len(calls), 1)                     # cooldown: no restart storm
            state["last"] -= 60
            self.assertTrue(cc.core_ensure(state))
            self.assertEqual(len(calls), 2)                     # cooldown over, still down: retried
        finally:
            cc.start_cchq, cc.cchq_status, cc.load_config = orig

    def test_engine_is_launched_from_inside_the_repo(self) -> None:
        self.assertTrue((ROOT / "core" / "server.py").exists())
        src = (ROOT / "server.py").read_text(encoding="utf-8")
        self.assertIn('ROOT / "core" / "server.py"', src)


SPECS = cc._service_specs({"services": [
    {"name": "Antigravity Discord Bot", "match": [{"process": "AntigravityBotTray"}, {"all": ["antigravity-discord-bridge", "bot.py"]}]},
    {"name": "My Discord Bridge", "match": [{"all": ["bridge.py", "my-agent"], "none": ["antigravity"]}]},
    {"name": "ComfyUI Local Server", "match": [{"all": ["comfyui", "main.py"], "none": ["comfyui-mcp"]}]},
]})


class VitalsTests(unittest.TestCase):
    def test_shell_probe_never_self_matches_services(self) -> None:
        procs = [
            {
                "pid": 999,
                "ppid": 1,
                "name": "powershell.exe",
                "cmd": "powershell -NoProfile -Command \"$comfy = '*ComfyUI*main.py*'; '*my-agent*bridge.py*'\"",
                "ram": 80 * 1024 * 1024,
            },
            {
                "pid": 500,
                "ppid": 1,
                "name": "python.exe",
                "cmd": r"C:\Users\me\my-agent\comfyui-mcp\.venv\Scripts\python.exe C:\Users\me\my-agent\comfyui-mcp\server.py",
                "ram": 60 * 1024 * 1024,
            },
        ]
        svcs = {s["name"]: s for s in cc._classify_services(procs, SPECS)}
        self.assertFalse(svcs["ComfyUI Local Server"]["online"])
        self.assertEqual(svcs["ComfyUI Local Server"]["ramMb"], 0.0)
        self.assertFalse(svcs["My Discord Bridge"]["online"])
        self.assertFalse(svcs["Antigravity Discord Bot"]["online"])
        self.assertFalse(svcs["CCHQ /OS Core Engine"]["online"])

    def test_service_detection_sums_parent_and_child_ram(self) -> None:
        MB = 1024 * 1024
        procs = [
            {"pid": 100, "ppid": 1, "name": "pythonw.exe", "cmd": r'"C:\Users\me\my-agent\backtalk\.venv\Scripts\pythonw.exe" bridge.py', "ram": 5 * MB},
            {"pid": 101, "ppid": 100, "name": "pythonw.exe", "cmd": r'"C:\uv\pythonw.exe" bridge.py', "ram": 20 * MB},
            {"pid": 200, "ppid": 1, "name": "python.exe", "cmd": r'"C:\ComfyUI\venv\Scripts\python.exe" C:\ComfyUI\main.py --lowvram', "ram": 100 * MB},
            {"pid": 201, "ppid": 200, "name": "python.exe", "cmd": r'"C:\uv\python.exe" C:\ComfyUI\main.py --lowvram', "ram": 8000 * MB},
            {"pid": 300, "ppid": 1, "name": "python.exe", "cmd": r'C:\Users\me\my-agent\backtalk\.venv\Scripts\python.exe C:\Users\me\mbl-command-center\core\server.py', "ram": 4 * MB},
            {"pid": 301, "ppid": 300, "name": "python.exe", "cmd": r'C:\uv\python.exe C:\Users\me\mbl-command-center\core\server.py', "ram": 76 * MB},
        ]
        svcs = {s["name"]: s for s in cc._classify_services(procs, SPECS)}
        self.assertTrue(svcs["My Discord Bridge"]["online"])
        self.assertEqual(svcs["My Discord Bridge"]["ramMb"], 25.0)
        self.assertTrue(svcs["ComfyUI Local Server"]["online"])
        self.assertEqual(svcs["ComfyUI Local Server"]["ramMb"], 8100.0)
        self.assertTrue(svcs["CCHQ /OS Core Engine"]["online"])
        self.assertEqual(svcs["CCHQ /OS Core Engine"]["ramMb"], 80.0)
        self.assertFalse(svcs["Antigravity Discord Bot"]["online"])

    def test_parse_agy_usage_matches_live_core_math(self) -> None:
        sample = (
            "Gemini Models\tWeekly Limit Remaining\t32%\t2026-12-19T22:33:40Z\n"
            "Gemini Models\tFive Hour Limit Remaining\t74%\t2026-12-16T10:33:21Z\n"
            "Claude and GPT models\tWeekly Limit Remaining\t100%\t\n"
        )
        parsed = cc._parse_agy_usage(sample)
        self.assertEqual(parsed["seven_day"]["pct"], 68.0)
        self.assertEqual(parsed["five_hour"]["pct"], 26.0)
        self.assertIsInstance(parsed["seven_day"]["resets"], int)
        self.assertEqual(cc._parse_agy_usage(""), {})

    def test_daily_note_endpoint_validates_date_and_indexes_notes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            daily = Path(td) / "01 - Daily Notes" / "12 - December 2026"
            daily.mkdir(parents=True)
            (daily / "2026-12-16.md").write_text("# Dec 16\nhello", encoding="utf-8")
            (Path(td) / "01 - Daily Notes" / "Daily Note Template.md").write_text("template", encoding="utf-8")
            cfg = {"paths": {"vaultDir": td}}

            prio = cc.get_priorities_payload(cfg)
            self.assertEqual(prio["availableDates"], ["2026-12-16"])
            self.assertEqual(prio["latestDate"], "2026-12-16")

            st, ok_note = cc.get_daily_note_payload(cfg, "2026-12-16")
            self.assertEqual(st, 200)
            self.assertTrue(ok_note["exists"])
            self.assertIn("hello", ok_note["content"])

            st, miss = cc.get_daily_note_payload(cfg, "2026-12-01")
            self.assertEqual(st, 200)
            self.assertFalse(miss["exists"])

            for bad in ("", "../Active Priorities", "2026-12-16.md", "2026/12/16", "2026-12-16/../x"):
                st, err = cc.get_daily_note_payload(cfg, bad)
                self.assertEqual(st, 400, f"expected 400 for {bad!r}")
                self.assertFalse(err["ok"])

    def test_custom_background_upload_magic_bytes_and_clear(self) -> None:
        import base64
        with tempfile.TemporaryDirectory() as td:
            orig_bg, orig_cfg = cc.BG_DIR, cc.CONFIG_FILE
            try:
                cc.BG_DIR = Path(td)
                cc.CONFIG_FILE = Path(td) / "config.json"
                cc.CONFIG_FILE.write_text(json.dumps({"brand": {"name": "MBL"}, "theme": {"preset": "mbl-ember", "colors": {"bg": "#0B0D10"}}}), encoding="utf-8")

                # Reject spoofed PNG (HTML/SVG payload)
                fake_png = "data:image/png;base64," + base64.b64encode(b"<svg onload=alert(1)>").decode()
                st, res = cc.save_custom_background({"dataUrl": fake_png})
                self.assertEqual(st, 400)
                self.assertFalse(res["ok"])

                # Reject non-PNG/JPG MIME
                st, res = cc.save_custom_background({"dataUrl": "data:image/svg+xml;base64,PHN2Zz4="})
                self.assertEqual(st, 400)

                # Accept real PNG header
                real_png = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16).decode()
                st, res = cc.save_custom_background({"dataUrl": real_png})
                self.assertEqual(st, 200)
                self.assertTrue(res["enabled"])
                p, mime = cc._find_bg_file()
                self.assertEqual(mime, "image/png")
                self.assertTrue(p.exists())

                # Switching to JPG replaces PNG cleanly
                real_jpg = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x00" * 16).decode()
                st, res = cc.save_custom_background({"dataUrl": real_jpg})
                self.assertEqual(st, 200)
                p, mime = cc._find_bg_file()
                self.assertEqual(mime, "image/jpeg")
                self.assertFalse((Path(td) / "custom-bg.png").exists())

                # Clear removes file and disables flag
                st, res = cc.save_custom_background({"clear": True})
                self.assertEqual(st, 200)
                self.assertFalse(res["enabled"])
                self.assertEqual(cc._find_bg_file(), (None, ""))
            finally:
                cc.BG_DIR, cc.CONFIG_FILE = orig_bg, orig_cfg

    def test_get_live_quotas_caches_failures_and_serializes_spawn(self) -> None:
        calls = []
        orig_run = cc._run_cmd
        orig_cache = dict(cc._QUOTAS_CACHE)
        try:
            cc._QUOTAS_CACHE["at"] = 0.0
            cc._QUOTAS_CACHE["agy"] = None
            cc._run_cmd = lambda args, timeout=10: (calls.append(args), "")[1]
            # First call fails/returns empty; second call within 15s must hit failure cache (no re-spawn)
            cc.get_live_quotas(force=False)
            cc.get_live_quotas(force=False)
            self.assertEqual(len(calls), 1)
            # Explicit force=True bypasses the failure cache
            cc.get_live_quotas(force=True)
            self.assertEqual(len(calls), 2)
        finally:
            cc._run_cmd = orig_run
            cc._QUOTAS_CACHE.update(orig_cache)


class ModuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="mbl_mod_test_"))
        self.orig = cc.MODULE_DIRS
        d = self.tmp / "hello"
        d.mkdir()
        (d / "module.json").write_text(json.dumps({"name": "Hello", "entry": "tab.js"}), encoding="utf-8")
        (d / "tab.js").write_text("// tab", encoding="utf-8")
        (d / "api.py").write_text("GET = {'hi': lambda ctx, q: (200, {'ok': True, 'q': q.get('n')})}\n", encoding="utf-8")
        cc.MODULE_DIRS = [self.tmp]

    def tearDown(self) -> None:
        cc.MODULE_DIRS = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_discover_and_call(self) -> None:
        self.assertEqual([m["id"] for m in cc.get_modules_payload()["modules"]], ["hello"])
        self.assertEqual(cc.call_module("GET", "/api/mod/hello/hi", {"n": "1"}, {}), (200, {"ok": True, "q": "1"}))

    def test_disabled_or_unknown_is_refused(self) -> None:
        self.assertEqual(cc.call_module("GET", "/api/mod/hello/hi", {}, {"modules": {"hello": False}})[0], 404)
        self.assertEqual(cc.call_module("GET", "/api/mod/hello/nope", {}, {})[0], 404)
        self.assertEqual(cc.call_module("GET", "/api/mod/../hi", {}, {})[0], 404)

    def test_only_web_files_are_served(self) -> None:
        self.assertIsNotNone(cc.module_file("/modules/hello/tab.js"))
        for bad in ("/modules/hello/api.py", "/modules/hello/module.json", "/modules/hello/..", "/modules/../server.py"):
            self.assertIsNone(cc.module_file(bad), bad)


class AddModuleTests(unittest.TestCase):
    def test_add_module_writes_a_starter_only_inside_user_modules(self):
        with tempfile.TemporaryDirectory() as d:
            saved = cc.ROOT, cc.MODULE_DIRS
            cc.ROOT, cc.MODULE_DIRS = Path(d), [Path(d) / "user-modules"]
            try:
                st, out = cc.create_module('../../My </script> Tab')
                self.assertEqual((st, out["id"]), (200, "my-script-tab"))
                self.assertEqual(Path(out["path"]), Path(d) / "user-modules" / "my-script-tab")
                self.assertIn("my-script-tab", cc.discover_modules())
                self.assertNotIn("</script>", (Path(out["path"]) / "tab.js").read_text(encoding="utf-8"))
                self.assertEqual(cc.create_module("my script tab")[0], 409)
                self.assertEqual(cc.create_module("  ...  ")[0], 400)
            finally:
                cc.ROOT, cc.MODULE_DIRS = saved


class StopCoreTests(unittest.TestCase):
    def test_watchdog_leaves_a_stopped_core_alone(self):
        saved = cc.BG_DIR, cc.cchq_status, cc.start_cchq, cc.load_config
        calls = []
        with tempfile.TemporaryDirectory() as d:
            cc.BG_DIR = Path(d)
            cc.cchq_status = lambda: {"online": False, "url": "/core/"}
            cc.start_cchq = lambda cfg: calls.append(1)
            cc.load_config = lambda: {}
            try:
                (Path(d) / "core.stopped").write_text("x", encoding="utf-8")
                self.assertFalse(cc.core_ensure({}))
                (Path(d) / "core.stopped").unlink()
                self.assertTrue(cc.core_ensure({}))
                self.assertEqual(calls, [1])
            finally:
                cc.BG_DIR, cc.cchq_status, cc.start_cchq, cc.load_config = saved


class CoreAutostartTests(unittest.TestCase):
    def test_manual_start_setting_holds_the_core_until_booted(self):
        saved = cc.BG_DIR, cc.cchq_status, cc.load_config, cc.CORE_WATCH["stop"]
        with tempfile.TemporaryDirectory() as d:
            cc.BG_DIR = Path(d)
            cc.cchq_status = lambda: {"online": False, "url": "/core/"}
            cc.CORE_WATCH["stop"] = True      # no loop, just the start-up decision
            try:
                for auto, held in ((False, True), (True, False)):
                    cc.load_config = lambda: {"coreAutostart": auto}
                    cc.core_watchdog().join(2)
                    self.assertEqual((Path(d) / "core.stopped").exists(), held)
            finally:
                cc.BG_DIR, cc.cchq_status, cc.load_config, cc.CORE_WATCH["stop"] = saved


class BrowserChoiceTests(unittest.TestCase):
    def test_browser_is_the_users_choice(self):
        import desktop
        fake = mock.patch.object(cc, "load_or_create_persistent_token", lambda: "test-token")   # never read the real one
        fake.start(); self.addCleanup(fake.stop)
        self.assertIsNone(desktop.browser_command(""))                       # system default
        self.assertIsNone(desktop.browser_command("no-such-browser"))
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "mybrowser.exe")
            Path(exe).write_bytes(b"")
            self.assertEqual(desktop.browser_command(exe), [exe, f"--app={desktop.URL}/?t=test-token"])
            fox = os.path.join(d, "firefox.exe")
            Path(fox).write_bytes(b"")
            self.assertIsNone(desktop.browser_command(fox))                  # no --app outside Chromium


class BundledSkillTests(unittest.TestCase):
    def test_add_copies_once_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as d:
            targets = [Path(d) / "a", Path(d) / "b"]
            (targets[0] / "tdd").mkdir(parents=True)
            (targets[0] / "tdd" / "SKILL.md").write_text("mine", encoding="utf-8")
            with mock.patch.object(cc, "skill_targets", lambda: targets):
                self.assertTrue(cc.add_skill("tdd")[1]["ok"])
            self.assertEqual((targets[0] / "tdd" / "SKILL.md").read_text(encoding="utf-8"), "mine")
            self.assertTrue((targets[1] / "tdd" / "SKILL.md").exists())

    def test_unknown_or_path_names_are_refused(self):
        for bad in ("..", "../static", "nope", None, ["tdd"]):
            self.assertFalse(cc.add_skill(bad)[1]["ok"], bad)


class ChatSetupTests(unittest.TestCase):
    def test_half_installed_venv_does_not_count(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cc, "ROOT", Path(d)), mock.patch.object(Path, "home", lambda: Path(d)):
            venv = Path(d) / "core" / ".venv"
            (venv / "Scripts").mkdir(parents=True)
            (venv / "Scripts" / "python.exe").write_text("", encoding="utf-8")
            self.assertIsNone(cc.core_python({}))
            for pkg in cc.CORE_PACKAGES:
                (venv / "Lib" / "site-packages" / pkg).mkdir(parents=True)
            self.assertEqual(cc.core_python({}), venv / "Scripts" / "python.exe")

    def test_local_config_sets_the_engine_port(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cc, "ROOT", Path(d)):
            (Path(d) / "core").mkdir()
            (Path(d) / "core" / "cchq.json").write_text('{"port": 8795}', encoding="utf-8")
            (Path(d) / "core" / "cchq.local.json").write_text('{"port": 9001}', encoding="utf-8")
            self.assertEqual(cc._core_port(), 9001)


if __name__ == "__main__":
    unittest.main(verbosity=2)
