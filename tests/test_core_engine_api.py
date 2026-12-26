"""API-level checks for the engine switch in core/server.py (token/Host/Origin guard + engine validation).
Loads the engine module under a private name (the Command Center also has a server.py) and never starts its loops."""
from __future__ import annotations

import tempfile
import asyncio
import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

CORE = Path(__file__).resolve().parent.parent / "core"
os.environ["JOS_NO_AUTOSTART"] = "1"
sys.path.insert(0, str(CORE))
os.environ["MBL_ENGINES_FILE"] = os.path.join(tempfile.mkdtemp(), "engines.json")   # never the real saved engines
with open(os.path.join(os.path.dirname(os.environ["MBL_ENGINES_FILE"]), "builtins.json"), "w") as f:
    f.write('["claude", "antigravity"]')
spec = importlib.util.spec_from_file_location("jos_core_server", CORE / "server.py")
jos = importlib.util.module_from_spec(spec)
spec.loader.exec_module(jos)

from starlette.testclient import TestClient  # noqa: E402


class CustomEngineTests(unittest.TestCase):
    def test_bad_entries_are_dropped(self):
        specs = jos.engine_specs([{"id": "claude", "command": ["x"]}, {"id": "ok", "command": ["x"]},
                                  {"id": "ok", "command": ["y"]}, {"id": "no", "command": "rm -rf"},
                                  {"id": "f", "url": "file:///etc/passwd"}, {"id": "web", "url": "http://127.0.0.1:1/v1"}, "junk"])
        self.assertEqual([s["id"] for s in specs], ["ok", "web"])

    def test_command_engine_round_trip_and_history(self):
        script = "import sys; d = sys.stdin.read(); print('turns=%d' % d.count('User: '), d.splitlines()[-1])"
        bot = jos.CustomChat({"id": "echo", "label": "Echo", "command": [sys.executable, "-c", script]})

        async def go():
            await bot._turn("hello", False)
            await bot._turn('again & "quoted"', False)

        asyncio.run(go())
        self.assertEqual(bot.turns, 2)
        self.assertIn('turns=2 User: again & "quoted"', bot.history[-1][1])


class ApiKeyEngineTests(unittest.TestCase):
    def test_form_input_is_checked(self):
        ok = {"label": "My GPT", "url": "https://api.openai.com/v1/chat/completions", "model": "m", "key": "k"}
        self.assertEqual(jos.new_api_engine(ok, ("claude",))["id"], "my-gpt")
        for bad in ({"url": "http://example.com/v1"}, {"url": "file:///x"}, {"model": ""}, {"label": "Claude"}):
            with self.assertRaises(ValueError):
                jos.new_api_engine({**ok, **bad}, ("claude",))

    def test_wrong_model_name_is_caught_with_a_suggestion(self):
        offered = ["qwen/qwen4-35b-a3b", "z-ai/glm"]
        with self.assertRaisesRegex(ValueError, "qwen/qwen4-35b-a3b"):
            jos.check_model("Qwen4", offered)
        jos.check_model("z-ai/glm", offered)
        jos.check_model("anything", [])

    def test_picking_a_model(self):
        jos.save_engines([{"id": "p", "label": "P", "url": "https://a.b/v1/chat/completions", "model": "one", "key": "k"}])
        bot = jos.CustomChat(jos.stored_engines()[0])
        bot.models = ["one", "two"]
        self.assertFalse(bot.pick_model("three"))
        self.assertTrue(bot.pick_model("two"))
        self.assertEqual((jos.stored_engines()[0]["model"], jos.stored_engines()[0]["key"]), ("two", "k"))
        jos.save_engines([])

    def test_provider_errors_are_explained(self):
        self.assertTrue(jos.explain_http(404, "404 page not found", "m")[1])
        self.assertTrue(jos.explain_http(400, '{"detail":"Function id x: DEGRADED function cannot be invoked"}', "m")[1])
        self.assertFalse(jos.explain_http(504, "", "m")[1])
        self.assertIn("bad input", jos.explain_http(400, '{"error":{"message":"bad input"}}', "m")[0])
        self.assertTrue(jos.NOT_CHAT_RE.search("nvidia/llama-3.1-nemoguard-8b-topic-control"))
        self.assertFalse(jos.NOT_CHAT_RE.search("qwen/qwen4-35b-a3b"))

    def test_fresh_install_has_no_agents(self):
        saved = jos.ENGINE_STORE, jos.CFG.get("builtin_engines")
        with tempfile.TemporaryDirectory() as d:
            jos.ENGINE_STORE, jos.CFG["builtin_engines"] = Path(d) / "engines.json", []
            try:
                self.assertEqual(jos.enabled_builtins(), [])
                jos.set_builtin("claude", True)
                self.assertEqual(jos.enabled_builtins(), ["claude"])
                jos.set_builtin("claude", False)
                self.assertEqual(jos.enabled_builtins(), [])
            finally:
                jos.ENGINE_STORE, jos.CFG["builtin_engines"] = saved

    def test_only_models_that_answer_stay_in_the_menu(self):
        jos.save_engines([{"id": "q", "label": "Q", "url": "https://a.b/v1/chat/completions", "model": "gone", "key": "k"}])
        bot = jos.CustomChat(jos.stored_engines()[0])
        bot.models = ["gone", "down", "ok"]
        real, jos.probe_model = jos.probe_model, lambda u, k, m: {"gone": 404, "down": 0, "ok": None}[m]
        try:
            asyncio.run(bot.check_models("k"))
        finally:
            jos.probe_model = real
        saved = jos.stored_engines()[0]
        self.assertEqual((bot.broken, saved["hidden"], saved["model"]), ({"gone", "down"}, ["gone"], "ok"))
        jos.save_engines([])

    def test_store_never_yields_a_command_engine(self):
        saved = jos.ENGINE_STORE
        with tempfile.TemporaryDirectory() as d:
            jos.ENGINE_STORE = Path(d) / "engines.json"
            try:
                jos.save_engines([{"id": "x", "url": "https://a.b/c", "command": ["calc"]}, {"id": "y", "command": ["calc"]}])
                self.assertEqual(jos.stored_engines(), [{"id": "x", "url": "https://a.b/c"}])
            finally:
                jos.ENGINE_STORE = saved


class EngineApiTests(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(jos.app, base_url=f"http://127.0.0.1:{jos.PORT}")   # no `with`: lifespan (loops) not started
        self.h = {"x-jos-token": jos.TOKEN}
        self._saved = jos.ENGINE["active"]

    def tearDown(self):
        jos.ENGINE["active"] = self._saved

    def post(self, body, headers=None):
        return self.c.post("/api/engine", json=body, headers=self.h if headers is None else headers)

    def test_needs_token(self):
        self.assertEqual(self.post({"engine": "antigravity"}, headers={}).status_code, 403)
        self.assertEqual(self.post({"engine": "antigravity"}, headers={"x-jos-token": "nope"}).status_code, 403)

    def test_bad_host_and_origin_refused(self):
        r = self.c.post("/api/engine", json={"engine": "antigravity"}, headers={**self.h, "host": "evil.com"})
        self.assertEqual(r.status_code, 400)          # refused before the route
        r = self.c.post("/api/engine", json={"engine": "antigravity"}, headers={**self.h, "origin": "http://evil.com"})
        self.assertEqual(r.status_code, 403)

    def test_page_with_the_token_needs_proof_or_the_sign_in(self):
        self.assertEqual(self.c.get("/", headers={}).status_code, 401)
        r = self.c.get("/", headers={"x-cchq-proof": jos.identity_mac("proxy", "page")})
        self.assertEqual(r.status_code, 200)
        r = self.c.get("/?t=" + jos.identity_mac("engine", "login"))
        self.assertIn("httponly", r.headers["set-cookie"].lower())

    def test_switch_engines(self):
        r = self.post({"engine": "antigravity"})
        self.assertEqual(r.status_code, 200)
        self.assertIs(jos.active_chat(), jos.agy_chat)
        self.assertEqual(self.post({"engine": "claude"}).status_code, 200)
        self.assertIs(jos.active_chat(), jos.chat)

    def test_unknown_engine_rejected_including_nvidia(self):
        self.assertEqual(self.post({"engine": "openai"}).status_code, 400)
        self.assertEqual(self.post({"engine": "nvidia"}).status_code, 400)

    def test_snapshot_has_no_nvidia(self):
        jos.push_engine()
        self.assertNotIn("nvidia_models", jos.hub.snap["engine"])

    def test_voice_line_rejects_nvidia(self):
        r = self.c.post("/api/voice/engine", json={"engine": "nvidia"}, headers=self.h)
        self.assertEqual(r.status_code, 400)


class VoiceEngineTests(unittest.TestCase):
    def test_voice_only_uses_added_agents(self):
        for added, wanted, got in ((["antigravity"], "claude", "antigravity"), (["claude"], "claude", "claude"), ([], "claude", "")):
            with mock.patch.object(jos, "enabled_builtins", lambda: added):
                self.assertEqual(jos.voice_engine(wanted), got)


class ClaudeErrorTests(unittest.TestCase):
    def test_unstreamed_errors_are_shown(self):
        from types import SimpleNamespace as R
        why = jos.claude_error(R(is_error=True, result="Not logged in \u00b7 Please run /login"), False)
        self.assertIn("Not logged in", why)
        self.assertIn("run `claude`", why)
        with mock.patch.object(jos.shutil, "which", lambda name: None):
            self.assertIn("Install Claude Code", jos.claude_error(R(is_error=True, result="Not logged in"), False))
        self.assertEqual(jos.claude_error(R(is_error=True, result=None, errors=["boom"]), False), "boom")
        self.assertEqual(jos.claude_error(R(is_error=False, result="hi"), False), "")
        self.assertEqual(jos.claude_error(R(is_error=True, result="x"), True), "")


if __name__ == "__main__":
    unittest.main()
