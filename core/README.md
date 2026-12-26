# CCHQ

One local dashboard that runs **chat and the voice line together**: a teal particle-network core that reacts to the agent's state, vault vitals, the Claude usage gauge, top directives, skill buttons, a voice-call button, and a single transcript where chat and voice land side by side.

Launch: it starts with the Command Center (`python server.py`), which keeps it running and shows it under **Agents & Live Core**. Setup: see "Optional extras" in the main README.

## How it works

| Part | What it is |
|---|---|
| `server.py` | Starlette + uvicorn + SSE, run with **backtalk's venv** (`backtalk/.venv/Scripts/python.exe`), which already has every dependency. Nothing extra to install. |
| Chat | A real Claude Code session (Claude Agent SDK `ClaudeSDKClient`) in your `agent_dir`, `setting_sources=user/project/local` (so **CLAUDE.md loads and it is your full typed agent**), `bypassPermissions`, and the vault added as a dir. It streams token by token. A warm-up turn runs the startup at launch (one turn of usage). |
| Activity feed | Every tool call the chat session makes lands in the transcript as a row (spinner → green/red). Click a row for the exact command, the edit as removed/added text, or the written content, plus the tool's output (clipped). Subagent calls are indented. Built from the SDK's `AssistantMessage` ToolUseBlocks and `UserMessage` ToolResultBlocks. |
| Images | Paste (Ctrl+V), drag-drop anywhere, or **＋ img**. The browser downscales to ≤1568 px (PNG, or JPEG if the PNG is over ~3.5 MB), up to 6 per message, sent as base64 image blocks via `client.query(<async iterable>)`. A 240 px JPEG thumb is kept in the transcript. The server checks the type, base64 and size. Chat only: the voice line can't see images. |
| Questions | `AskUserQuestion` reaches the `can_use_tool` callback even with permissions bypassed, so the server holds it, shows a question box (options as buttons, pick-any for multiSelect, a free-text "own answer" field) and returns `updated_input={**input, "answers": {question text: label or [labels]}}`. Dismiss, Stop, New or 30 minutes without an answer turns it into a deny, and the agent asks in plain text instead. The orb goes amber "listening" while it waits. |
| Model picker | Dropdown in the header (next to the Claude/Antigravity switch) showing the current model; click for the list. List and current value follow the active engine. **Claude:** Default (settings) / Fable 5.2 / Opus 5.5 / Sonnet 5.5 / Haiku 5.5 (`CLAUDE_MODELS` in `server.py`), switched **live** with the SDK's `client.set_model()` (no reconnect, history kept). It is session-only: unlike `/model`, it does **not** write `~/.claude/settings.json` (verified 2026-12-04), and **New** or a rebuilt session keeps the picked model until the server restarts. Refused mid-reply (409), so wait or hit Stop. **Antigravity:** the `agy models` list. Posts to `/api/engine` (`claude_model` / `model`). Add a model by adding its id to `CLAUDE_MODELS`. |
| Voice | The **unchanged** backtalk voice line. The page's ••• button spawns `python -m backtalk.main` (hidden, stdin piped), types into it through stdin, hangs up by sending "goodbye <voice name>", reads `.voice_state` / `.voice_waveform` for the orb, and tails `backtalk/logs/backtalk.log` for the spoken transcript. backtalk's files are never modified. |
| Job Object | The voice child is put in a Windows Job Object with KILL_ON_JOB_CLOSE, so if the server dies in **any** way, the voice line dies too. backtalk ignores EOF on stdin, so without this, closing the server would orphan a hidden voice line holding the mic and port 8791. Tested with a hard kill. |
| Vitals | optional custom stat (see `stat` below), vault notes changed per day (14 days), today's `## Session` count, RAM (Windows API), top-3 open priorities from `Active Priorities.md` (**`(personal)`-tagged items are hidden** unless `show_personal: true`), project skills from `.claude/skills/`. |
| Usage | After each chat turn: the undocumented `get_usage` control request (the same trick backtalk uses). It can break on an SDK update; failures are logged once and the gauge just stays blank. |

**Two sessions, one memory.** Chat and voice are separate Claude sessions on purpose: voice is forced short and fast-model by backtalk's discipline, and typed chat should stay full-detail. They don't share conversation history; they share the vault.

## Security

The chat endpoint drives an agent with permissions bypassed, so any website could otherwise POST to localhost. Locked down:
- binds `127.0.0.1` only
- every API call needs the **per-launch random token**, which is served only inside the page's HTML (header `X-JOS-Token`, or `?token=` for the event stream)
- Host header must be `127.0.0.1:8795`/`localhost:8795` (blocks DNS rebinding); a present Origin must be this server (blocks CSRF)
- the token is never logged or written to disk

Tested: no token, wrong Origin, and a rebinding Host all return 403.

## Stopping the engine

The command center restarts the engine if it dies. To turn it off on purpose, use **Stop Core** above the Live Core; **Boot Live Core** (or reopening the app) starts it again. To start it only by hand, untick **Theme & Modules > Start the Live Core when the app opens**.

## No agents until you add one

A fresh install has no engine buttons. **+ / −** adds Claude Code or the Antigravity CLI (if installed and signed in), or any API provider, and removes them again. In config files: `"builtin_engines": ["claude"]`, and `"assistant_name"` for the name on Claude's replies.

## Your own engine

The chat can drive any agent, next to Claude Code and Antigravity. Add it to `cchq.local.json` and restart the server; it gets its own button.

```json
{
  "engines": [
    {"id": "qwen", "label": "Qwen", "command": ["ollama", "run", "qwen3"]},
    {"id": "nim", "label": "NIM", "url": "https://integrate.api.nvidia.com/v1/chat/completions",
     "model": "<model name>", "key_env": "NVIDIA_API_KEY"}
  ]
}
```

- `command`: the message goes in on stdin and whatever it prints is the reply. If your CLI only takes an argument, put `{prompt}` where it goes (not allowed for `.cmd`/`.bat` files). It runs in `agent_dir`.
- `url`: any OpenAI-compatible endpoint (Ollama, LM Studio, llama.cpp, NIM, hosted APIs). `key_env` names the environment variable holding the key.
- The server resends the recent conversation each turn. Set `"history": false` if your agent keeps its own session. `"system"` replaces the one-line context.
- **Images and screenshots:** many models can't read them. With NVIDIA NIM expect a `504` error and a disconnect while it tries to reconnect, so keep NIM to text. The page warns you when you attach one.
- **Model menu:** for a `url` engine it lists what the provider offers, so one key covers all its models (some may not be open to your account). A pick is remembered for engines added with `+`. When you add an engine with `+`, each listed model gets one one-token test request (lists up to 60; not local servers), so the menu holds the ones that answer. A very busy one is kept. A model that turns out to be unavailable is hidden from the menu (for good after a `404`; until restart for a temporary outage). Removing and re-adding the engine brings them back. Switching models starts that engine with a fresh memory, so the new model doesn't copy the old one.
- What you don't get: tool activity, question popups, the usage gauge. What the agent can do depends on the agent.
- A command runs with your account's rights, so only add ones you trust. The web page can't add or edit engines.

**Removing one:** `+ / −` lists your agents. **Remove** deletes one added there, along with its saved key (the key still works at the provider until you revoke it on their site). One from `cchq.local.json` is removed by deleting its entry and restarting.

**Or use the `+ / −` button** next to the engine buttons: pick a provider, paste your API key, type the model name. It is saved to `%LOCALAPPDATA%\MBLCommandCenter\engines.json` (your user folder, never the project) as plain text, the same as most command line tools. This works only on the PC itself, not from the phone.

## Config: `cchq.json`

Put your own settings in `cchq.local.json` (gitignored); it overrides `cchq.json`. Keys: `port`, `agent_dir`, `vault`, `backtalk_dir`, `chat_autostart` (false), `chat_model`, `show_personal`, `quick_actions`, `skill_labels`, and `stat` (`{"label", "file", "regex"}`, an optional sidebar number read from a file).

## Troubleshooting

- **Page says "reconnecting" forever:** the server is down. Run the launcher again. The page reloads itself once the server is back, because a restart issues a new token.
- **Voice button says "running elsewhere":** a voice line started outside the dashboard holds port 8791. The page still shows its transcript and orb states, but it can't type into or hang up that one. Say "goodbye <voice name>" there first.
- **Voice starts, then nothing:** read the end of `backtalk/logs/backtalk.log` (look for `BRAIN CONNECT`), then the backtalk TROUBLESHOOTING.md. The page's own stdout tail of the child is `voice.tail` in the server.
- **Chat stuck on "connecting" or "error":** `logs/cchq.log` has `[chat] connect failed: ...`. Hit **New** to rebuild the session.
- **Question box never appears / the agent asks in text instead:** look for `can_use_tool` problems in `logs/cchq.log`. The answer shape (`answers` keyed by question text) is undocumented CLI behavior and was verified against the bundled CLI on 2026-12-03; a CLI update could change it.
- **Image rejected ("bad image data"):** it was over ~5 MB after downscaling, or not one of jpeg/png/webp/gif.
- **Usage gauge blank:** look for a `[usage]` line in `logs/cchq.log`. The control request's shape changed, or it failed; nothing else depends on it.
- **Port 8795 busy:** change `port` in `cchq.local.json`.
- **`CLIJSONDecodeError ... exceeded maximum buffer size of 1048576 bytes` (chat turn dies, often right after a screenshot):** one SDK message (usually an image tool result) was over the Agent SDK's 1 MB default. Fixed 2026-12-04: `max_buffer_size` is 64 MB in `server.py` (and backtalk's `brain.py`), and screen-control now returns JPEG. If it ever comes back, check those two options survived an edit.
- **Slash commands in the chat box (verified 2026-12-04):** text goes straight to the SDK, which runs built-in commands itself. Print-only ones work (`/usage` and `/model` print their output). There are no interactive pickers, so `/model` with no argument just lists the names; use `/model sonnet` etc. A `/model <name>` switch is saved as the new default in `~/.claude/settings.json` (`"model"`) even though the command says "this session only" (verified 2026-12-04: `/model sonnet` flipped it from opus). So **New** and other Claude Code sessions start on the new model too; switch back with `/model opus`. Use the bare name (`sonnet`), not "sonnet 5" (the space makes it `sonnet5`, not found). Use **New** instead of `/clear`. Skill commands reach the agent as normal.
- **Restarting the engine from inside the dashboard chat:** the chat runs inside `server.py`, so a restart kills the turn that asked for it. Use `tools/restart.ps1`, launched detached via `Invoke-CimMethod Win32_Process -MethodName Create` (escapes the caller's process tree): it stops the engine's port listener and waits for the command center's `core_watchdog()` to respawn it, verifies `/api/ping`, and writes `logs/restart-check.txt`. Reload the open window afterwards (the page token changes every launch).

## Files

`server.py` · `static/index.html` · `static/style.css` · `static/orb.js` (canvas particle network: idle / listening / working / speaking / error) · `static/app.js` (events, transcript with escape-first markdown, composer, vitals, auto state) · `cchq.json` · `logs/` · `extension/` (loaded into your browser once).

## Add-ons (added 2026-12-04)

An add-on is a folder in `static/addons/<id>/` listed in `static/addons/addons.json` (`id`, `name`, `entry` js, optional `css`, `enabled`). `app.js` loads every enabled one at page load and hands it `window.JOS`: `card(id)` (a slot in the right sidebar's Add-ons section), `pane(id, title)` (a full pane over the core stage, with a "Back to core" bar), `showStage(id)` / `hideStage()`, `on('voice'|'bus'|'stage', fn)`, `state()`, `toast`, `esc`, `post`. Add-ons never edit the core files. Static files are served live, so a new or changed add-on only needs a page reload (F5), never a server restart.

### YT Music (`static/addons/ytmusic/`)

- **Pane:** the real `music.youtube.com` (library, search, playlists, your Premium login) in an iframe over the core. Loads on first Open or first command, then stays alive when you go back to the core, so music keeps playing.
- **Why an extension is needed:** YT Music sends `X-Frame-Options: SAMEORIGIN`, which stops any other page from framing it. `extension/` ("CCHQ frame bridge", MV3) removes **only that header**, **only on `sub_frame` loads of music.youtube.com started by the dashboard (127.0.0.1 / localhost) or by YT Music itself**, so other websites still cannot frame it; YT Music's CSP is untouched (it has no `frame-ancestors`, checked 2026-12-04). It also injects `ytm-bridge.js` (page world, only when framed by `127.0.0.1:8795`/`localhost:8795`, origin-checked both ways), which runs play/pause/toggle/next/prev/volume/duck through YT's `#movie_player` API and reports now-playing (Media Session metadata) once a second.
- **Browser:** your choice. `"browser"` in the command center's `config.json` takes `chrome`, `edge`, `brave`, `ego` or the full path to any Chromium browser, and opens the app window inside your normal profile (your Google login included). Empty opens a tab in your default browser. For the YT Music pane, install the extension once: your browser's extensions page > Developer mode on > Load unpacked > `core\extension`. Leave Developer mode on; after editing the extension hit its reload arrow.
- **Sidebar card:** cover art, title/artist, play state, ⏮ ⏯ ⏭, Open/Core toggle.
- **Auto-duck:** while the voice line is listening/thinking/speaking, music drops to 20% of your volume; restored 1.2 s after it goes idle.
- **Agent control:** `tools/ytm.py` (run with `tools/.venv/Scripts/python.exe`, which has `ytmusicapi`; separate venv so backtalk's stays clean). Commands: `play|video|album|playlist|artist <query>`, `liked`, `pause|resume|toggle|next|prev`, `volume N`, `open|close`, `--show` to pop the pane. It writes `static/addons/ytmusic/cmd.json`; the page polls it every ~0.7 s and runs a command once if it's new and under 20 s old. Search is public (no login, no key). Both chat and voice agents can call it.
- **Autoplay:** so voice-triggered plays aren't blocked, set Sound to Allow in your browser for `http://127.0.0.1:8765` and `https://music.youtube.com` (site settings).
- **Limits:** the agent can't read back what's playing (the now-playing info lives in the page; no server endpoint yet). If the dashboard page isn't open, commands expire after 20 s.
- **Troubleshooting:** sidebar says Add-ons "loading" forever with no card → the page is running a stale cached `app.js` (happened 2026-12-04; fixed with `?v=` asset URLs + `Cache-Control: no-cache` on `/static`, so F5 should always fetch fresh now). Blank pane / card says "no bridge" → extension not loaded or disabled in this profile (check `chrome://extensions` in that window). Pane shows Google's "refused to connect" → the header rule isn't applying (extension disabled, or YT changed headers: re-run `curl -sI https://music.youtube.com/ | grep -i frame`). Commands do nothing → check `cmd.json` changed, the page console for errors, and that the page was reloaded after an add-on edit. Search errors → `ytmusicapi` broke on a YouTube change: `uv pip install -U --python tools/.venv/Scripts/python.exe ytmusicapi`.
- **Premium sign-in:** uses whatever Google account your browser is signed into.
