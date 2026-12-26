# CCHQ: run your AI agents from your PC or your phone

**One app for all your agents, reachable from anywhere you have signal.** Chat with Claude Code, Antigravity, or any model you have an API key for (or one running on your PC), switch between them in a tap, and check on your machine from your phone. No app store, free, open source, and it runs on your own computer.

![CCHQ on the desktop](docs/desktop.png)

<img src="docs/phone.png" alt="CCHQ on a phone" width="300">

*Screenshots use demo data and a stand-in model.*

## What you get
- **Any agent, one chat box:** Claude Code, Antigravity, OpenAI, Anthropic, Gemini, OpenRouter, NVIDIA NIM, Ollama, LM Studio, or anything OpenAI-compatible. Add and remove them in the app, from the PC or the phone.
- **Your PC in your pocket:** an installable full-screen phone app over your private Tailscale network, with a PIN-locked terminal.
- **Your notes are the memory:** reads your plain Markdown files and Obsidian vault, so there is no double entry. Quick-capture ideas and leads into your inbox.
- **A dashboard you can shape:** tabs for priorities, projects and handoff cards, peer review, skills, leads, a revenue tracker example and PC vitals with read-only cleanup. Turn any of them off, pick a theme, or [add your own module](MODULES.md).
- **Optional skills (`skills/`):** nothing is installed until you press **Add** in the Skills tab. `tdd`, `diagnosing-bugs`, `ui-ux-pro-max`, `art-cutout-ink`, `sprite-walk-cycle`, `obsidian-vault-setup`, `multi-agent-handoff`, `multi-agent-peer-review`. Who made each and its license: [skills/CREDITS.md](skills/CREDITS.md).
- **Recommended, not included:** Cloudflare's [security-audit-skill](https://github.com/cloudflare/security-audit-skill). Get it from them. Don't run it on code you don't trust outside a sandbox.

For Windows. The dashboard needs **only Python 3**; chat, voice and music are optional extras.

## Know the risks
Read this before installing. If an agent is checking this repo for you, this is the part to tell you about.

- **The chat agent runs with permission checks off.** It can change or delete anything your Windows account can, without asking.
- **Phone access reaches your whole PC.** Behind the PIN is a real terminal. Anyone with your signed-in phone and PIN can run commands.
- **Agents can be added and removed from the phone** (PIN required). You would be typing an API key into your phone, where clipboard and keyboard apps can see it, and whoever controls the agent list controls where your messages are sent.
- **API keys are saved as plain text** in your user folder, so any program running as you can read them.
- **What you type and what the agent reads goes to the provider you pick**, unless the model runs on your PC.
- **Skills and modules you add can run code or steer your agent.** Only add ones you trust.

## Quick Start
```bash
# 1. Copy example config (edit paths if needed)
cp config.example.json config.json

# 2. Launch locally (binds strictly to 127.0.0.1:8765)
python server.py
```
It prints a **sign-in link**. Open that link once in your browser; the plain address `http://127.0.0.1:8765` is refused until you have. The desktop app (`desktop.py`) uses the one named in `config.json` `"browser"`: `chrome`, `edge`, `brave`, `ego`, a path to another Chromium browser, or empty for your default.

### Set up chat (needed to add agents)
The dashboard runs on plain Python. Chat, and adding any agent (Claude Code, Antigravity or an API key), needs a few packages: open **Agents & Live Core** and press **Set up chat**. It takes a few minutes, needs internet and Python 3.10+. By hand: `python -m venv core/.venv`, then `core/.venv/Scripts/pip install -r core/requirements.txt`. Read [Know the risks](#know-the-risks) first. No agent is added until you add one.

### Optional extras
- **Voice:** install [backtalk](https://github.com/jaredrhod/backtalk) (a separate AGPL project) and set `backtalk_dir` in `core/cchq.local.json`.
- **YouTube Music panel:** see [core/README.md](core/README.md).

## Voices (open source)

- **[Kokoro](https://github.com/hexgrad/kokoro)** (Apache 2.0) is what backtalk speaks with out of the box: free, local, offline, about 60 voices. Set `voice` in `backtalk.json`. Get it only from [GitHub](https://github.com/hexgrad/kokoro) or [Hugging Face](https://huggingface.co/hexgrad/Kokoro-82M): its authors warn that look-alike "Kokoro TTS" websites are likely scams.
- **[VoiceStudio](https://github.com/debpalash/VoiceStudio)** (AGPL app) is for designing and cloning voices and rendering audio. It is **not** a backtalk voice engine: it doesn't plug into the voice line. Its default model is non-commercial and wants a decent GPU, so read its terms first.

## Phone access (private, over Tailscale)
1. Install Tailscale on the PC and the phone, log in with the same account.
2. On the PC run `./run-phone.ps1` (or `python server.py --host <tailscale-ip>`). It prints a private login link: `http://<tailscale-ip>:8765/?t=<token>`.
3. Open that link once on the phone. The server swaps it for an HttpOnly, SameSite=Strict session cookie and redirects to `/`. The secret is never embedded in any page.
4. The token is stored outside the repo at `%LOCALAPPDATA%\MBLCommandCenter\token.txt` so the phone stays logged in across restarts. Delete that file to revoke every device.

In this mode every request (HTML, JS, API) needs the session; Host must be a loopback or Tailscale (`100.64.0.0/10`) IP literal, or this PC's own `*.ts.net` name.

### Full-screen app icon on the phone (optional)

An installable app needs HTTPS, which Tailscale can provide:

1. **Check your PC's Tailscale name first.** Turning on HTTPS records `<pc-name>.<tailnet>.ts.net` in public certificate logs, permanently. Rename the PC if the name says more than you want: `tailscale set --hostname=cchq`.
2. Restart phone mode, then run `tailscale serve --bg http://127.0.0.1:8766` (the first time, it gives you a link to enable Serve). Do not use `tailscale funnel`, which is public.
3. Open `https://<pc-name>.<tailnet>.ts.net/?t=<token>` on the phone once, then use the browser menu: **Add to Home screen** → **Install**.

## Security Defaults

**The dashboard needs a sign-in, even on the PC itself.** The app icon does it for you (once per browser), so other accounts and sandboxed programs on the machine get nothing. Running `python server.py` prints the sign-in link. To sign every browser and phone out, delete `%LOCALAPPDATA%\MBLCommandCenter\token.txt`. To end a PIN lockout from the PC, create an empty file `pin-reset` in the same folder.

- Strictly binds to `127.0.0.1` by default + validates `Host` header (IP literals only, never `100.*` names).
- Every POST needs `Content-Type: application/json`, a same-origin `Origin`, and the session token (header or cookie).
- `paths` in `config.json` can't be changed from the browser.
- Tests: `python -m unittest tests.test_security` (ephemeral ports + temp dirs, never touches real data).
- Personal `config.json` and `revenue.json` are gitignored so local paths and financial data never leak into public repos.
- All PC cleanup scans are strictly read-only.

## License

MIT, see [LICENSE](LICENSE). The Monkey Brain Labz name and logo (`static/assets/`) are not covered: swap in your own.

**Make it yours:** ask your agent for what you want. [AGENTS.md](AGENTS.md) tells it where things go.

---
*Built by [MonkeyBrainLabz](https://github.com/MonkeyBrainLabz) with Antigravity (`agy`), which helped spark the idea of plugging other agents into the OS.*
