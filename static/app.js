const PRESETS = {
  "mbl-ember": {
    label: "MBL Ember (Default)",
    colors: { bg: "#0B0D10", surface: "#14181F", surfaceAlt: "#1A2029", border: "#232933", accent: "#FF6A00", accent2: "#22D3EE", text: "#F3F4F6", muted: "#9CA3AF" }
  },
  "midnight-cyan": {
    label: "Midnight Cyan",
    colors: { bg: "#070B14", surface: "#0F172A", surfaceAlt: "#162033", border: "#1E293B", accent: "#06B6D4", accent2: "#38BDF8", text: "#F8FAFC", muted: "#94A3B8" }
  },
  "stealth-mono": {
    label: "Stealth Monochrome",
    colors: { bg: "#09090B", surface: "#121215", surfaceAlt: "#1C1C21", border: "#27272A", accent: "#E4E4E7", accent2: "#A1A1AA", text: "#FAFAFA", muted: "#A1A1AA" }
  },
  "terminal-green": {
    label: "Terminal Green",
    colors: { bg: "#060B07", surface: "#0C150E", surfaceAlt: "#122116", border: "#1C3522", accent: "#22C55E", accent2: "#4ADE80", text: "#ECFDF5", muted: "#86EFAC" }
  },
  "clean-light": {
    label: "Clean Light",
    colors: { bg: "#F4F6F8", surface: "#FFFFFF", surfaceAlt: "#F1F5F9", border: "#CBD5E1", accent: "#EA580C", accent2: "#0284C7", text: "#0F172A", muted: "#475569" }
  }
};

const MODULE_LABELS = {
  terminal: "PC Terminal",
  agents: "Agents & Live Core",
  priorities: "Priorities & Feed",
  projects: "Projects & Handoffs",
  reviews: "Peer Review Queue",
  skills: "Skills & Cloud GPU",
  leads: "Leads & Docs",
  vitals: "OS Vitals & Cleanup"
};

// Phone / remote access: the Live Core (CCHQ engine) is served through this server at /core/,
// so it works from the phone too; remote sessions must unlock it with the PIN first.
const IS_REMOTE = !["127.0.0.1", "localhost", "[::1]", "::1"].includes(location.hostname);

let CONFIG = null;
let ACTIVE_TAB = "agents";
let TERM_ES = null;
let VITALS_TIMER = null;
let VITALS_INFLIGHT = false;
let QUOTAS_TIMER = null;
let QUOTAS_INFLIGHT = false;
const LIVE_QUOTAS = {};
let AGENTS_SUBTAB = "live";
let CCHQ_LOADED = false;

const $ = (sel) => document.querySelector(sel);

/* ───────── Modules ─────────
   Each module script calls CC.register("<id>", { render(area) {...} }). See MODULES.md. */
const MODULES = {};
window.CC = {
  register(id, def) { MODULES[id] = def; },
  get: (id, route) => apiGet(`/api/mod/${id}/${route}`),
  post: (id, route, body) => apiPost(`/api/mod/${id}/${route}`, body),
  escapeHtml: (s) => escapeHtml(s),
  toast: (m) => showToast(m),
  config: () => CONFIG,
  $,
};

async function loadModules() {
  let list = [];
  try { list = (await apiGet("/api/modules")).modules || []; } catch { return; }
  const nav = $("#navList");
  const before = nav.querySelector('[data-tab="vitals"]');
  for (const m of list) {
    MODULE_LABELS[m.id] = m.name;
    MODULES[m.id] = MODULES[m.id] || null;
    if (nav.querySelector(`[data-tab="${m.id}"]`)) continue;
    const btn = document.createElement("button");
    btn.className = "nav-item";
    btn.dataset.tab = m.id;
    btn.textContent = m.name;
    nav.insertBefore(btn, before);
    if (CONFIG.modules?.[m.id] === false) continue;
    if (m.style) {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = `/modules/${m.id}/${m.style}`;
      document.head.appendChild(link);
    }
    await new Promise((done) => {
      const s = document.createElement("script");
      s.src = `/modules/${m.id}/${m.entry}`;
      s.onload = done;
      s.onerror = () => { showToast(`Module "${m.name}" failed to load.`); done(); };
      document.body.appendChild(s);
    });
  }
}

async function renderModule(id, area) {
  try {
    await MODULES[id].render(area);
  } catch (err) {
    area.innerHTML = `<div class="card"><div class="muted">This module failed: ${escapeHtml(err?.message || err)}</div></div>`;
  }
}

function showToast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => t.classList.add("hidden"), 2800);
}

const MBL_TOKEN = document.querySelector('meta[name="mbl-token"]')?.content || "";

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function applyTheme(cfg) {
  const c = cfg.theme?.colors || PRESETS["mbl-ember"].colors;
  const r = document.documentElement.style;
  r.setProperty("--bg", c.bg);
  r.setProperty("--surface", c.surface);
  r.setProperty("--surface-alt", c.surfaceAlt || c.surface);
  r.setProperty("--border", c.border);
  r.setProperty("--accent", c.accent);
  r.setProperty("--accent2", c.accent2);
  r.setProperty("--text", c.text);
  r.setProperty("--muted", c.muted);

  $("#brandName").textContent = cfg.brand?.name || "Monkey Brain Labz";
  $("#brandSubtitle").textContent = cfg.brand?.subtitle || "Command Center OS";
  document.title = `${cfg.brand?.name || "MBL"} — Command Center`;

  // Custom tab background (non-Live-Core tabs only)
  const bg = cfg.theme?.background || {};
  const area = $("#contentArea");
  if (area) {
    if (bg.enabled) {
      const v = Number(bg.v || 0);
      const dim = Math.max(0, Math.min(95, Number(bg.dim ?? 55))) / 100;
      const blur = Math.max(0, Math.min(24, Number(bg.blur ?? 0)));
      area.style.setProperty("--custom-bg-url", `url("/api/background?v=${v}")`);
      area.style.setProperty("--custom-bg-dim", String(dim));
      area.style.setProperty("--custom-bg-blur", `${blur}px`);
      area.classList.add("has-custom-bg");
    } else {
      area.classList.remove("has-custom-bg");
      area.style.removeProperty("--custom-bg-url");
    }
  }

  // Apply modular tab visibility
  const mods = cfg.modules || {};
  document.querySelectorAll(".nav-item").forEach((btn) => {
    const key = btn.dataset.tab;
    btn.classList.toggle("hidden", mods[key] === false || (key === "terminal" && !IS_REMOTE));
  });
}

async function apiGet(url) {
  const res = await fetch(url, {
    cache: "no-store",
    headers: MBL_TOKEN ? { "X-MBL-Token": MBL_TOKEN } : {}
  });
  return res.json();
}

async function apiPost(url, body) {
  const headers = { "Content-Type": "application/json" };
  if (MBL_TOKEN) headers["X-MBL-Token"] = MBL_TOKEN;
  const res = await fetch(url, {
    method: "POST",
    headers,
    body: JSON.stringify(body)
  });
  return res.json();
}

function openTextModal(title, content) {
  $("#textModalTitle").textContent = title;
  $("#textModalContent").textContent = content;
  $("#textModal").classList.remove("hidden");
}

function notifyCoreVisibility(visible) {
  const frame = $("#cchqFrame");
  if (!frame || !frame.contentWindow) return;
  try {
    frame.contentWindow.postMessage({ type: "mbl-core-visibility", visible: !!visible }, window.location.origin);
  } catch {}
}

let coreWaits = 0, coreTimer = 0;

async function syncLiveCore(forceReload = false) {
  const pill = $("#coreStatusPill");
  const bootBtn = $("#bootCoreBtn");
  const offlineBox = $("#coreOfflineBox");
  const frame = $("#cchqFrame");

  const st = await apiGet("/api/cchq/status");
  $("#stopCoreBtn").classList.toggle("hidden", !st.online);
  if (st.online) {
    coreWaits = 0;
    pill.textContent = "Online";
    pill.className = "pill pill-ok";
    bootBtn.classList.add("hidden");
    offlineBox.classList.add("hidden");
    frame.classList.remove("hidden");
    if (!CCHQ_LOADED || forceReload) {
      frame.onload = () => notifyCoreVisibility(ACTIVE_TAB === "agents" && AGENTS_SUBTAB === "live");
      frame.src = st.url;
      CCHQ_LOADED = true;
    } else {
      notifyCoreVisibility(true);
    }
  } else {
    const needsSetup = st.installed === false;
    $("#coreOfflineText").textContent = st.setupRunning
      ? "Setting up chat: downloading packages. This takes a few minutes."
      : needsSetup
        ? (st.setupError || "Chat needs a one-time setup: it installs a few Python packages into core/.venv. The chat agent runs with permission checks off, so an agent you add can change files without asking.")
        : "Click below to boot the Live Core: chat with your agents, voice line and add-ons.";
    const big = $("#bootCoreBigBtn");
    big.textContent = st.setupRunning ? "Setting up..." : needsSetup ? "Set up chat" : "Boot Live Core Now";
    big.disabled = !!st.setupRunning;
    big.onclick = needsSetup ? setupLiveCore : bootLiveCore;
    if (st.setupRunning) {
      clearTimeout(coreTimer);
      coreTimer = setTimeout(() => syncLiveCore(), 3000);
    } else if (st.starting && !needsSetup && coreWaits < 30) {      // the app just opened: keep looking until it's up
      coreWaits += 1;
      clearTimeout(coreTimer);
      coreTimer = setTimeout(() => syncLiveCore(), 1500);
    }
    pill.textContent = "Offline";
    pill.className = "pill pill-warn";
    bootBtn.classList.toggle("hidden", needsSetup || !!st.setupRunning);
    offlineBox.classList.remove("hidden");
    frame.classList.add("hidden");
  }
}

async function stopLiveCore() {
  if (!confirm("Stop the Live Core? Its chat session and voice line end until you boot it again.")) return;
  const res = await apiPost("/api/cchq/stop", {});
  showToast(res.ok ? "Live Core stopped." : (res.error || "Couldn't stop it."));
  if (res.ok) {
    $("#cchqFrame").src = "about:blank";
    CCHQ_LOADED = false;
  }
  await syncLiveCore();
}

async function setupLiveCore() {
  const res = await apiPost("/api/cchq/setup", {});
  if (!res.ok) showToast(res.error || "Couldn't start the setup.");
  await syncLiveCore();
}

async function bootLiveCore() {
  showToast("Booting CCHQ Live Core...");
  const res = await apiPost("/api/cchq/start", {});
  if (res.online) {
    showToast("Live Core is online!");
    await syncLiveCore(true);
  } else {
    showToast(res.error || "Starting... click Reload in a moment.");
    setTimeout(() => syncLiveCore(true), 2500);
  }
}

async function renderTab(tab) {
  ACTIVE_TAB = tab;
  closeStreams();
  $("#pageTitle").textContent = MODULE_LABELS[tab] || tab;
  document.querySelectorAll(".nav-item").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
  });
  $("#sidebar").classList.remove("open");

  const coreShell = $("#liveCoreShell");
  const area = $("#contentArea");

  if (tab === "agents" && AGENTS_SUBTAB === "live" && IS_REMOTE) {
    const g = await apiGet("/api/term/state");
    if (g.ok && !g.unlocked) {
      coreShell.classList.add("hidden");
      notifyCoreVisibility(false);
      area.classList.remove("hidden");
      return renderPinScreen(area, g.pinSet ? "unlock" : "setup", () => renderTab("agents"));
    }
  }
  if (tab === "agents" && AGENTS_SUBTAB === "live") {
    coreShell.classList.remove("hidden");
    area.classList.add("hidden");
    $("#subLiveCoreBtn").className = "btn btn-sm btn-primary";
    $("#subRosterBtn").className = "btn btn-sm btn-outline";
    return syncLiveCore(false);
  }

  coreShell.classList.add("hidden");
  notifyCoreVisibility(false);
  area.classList.remove("hidden");
  area.innerHTML = `<div class="muted">Loading ${escapeHtml(MODULE_LABELS[tab] || tab)}...</div>`;

  if (tab === "terminal") return renderTerminal(area);
  if (tab === "priorities") return renderPriorities(area);
  if (tab === "agents") return renderAgents(area);
  if (tab === "projects") return renderProjects(area);
  if (tab === "reviews") return renderReviews(area);
  if (tab === "skills") return renderSkills(area);
  if (tab === "leads") return renderLeads(area);
  if (MODULES[tab]) return renderModule(tab, area);
  if (tab === "vitals") return renderVitals(area);
}


function closeStreams() {
  if (TERM_ES) { TERM_ES.close(); TERM_ES = null; }
  if (VITALS_TIMER) { clearInterval(VITALS_TIMER); VITALS_TIMER = null; }
  VITALS_INFLIGHT = false;
  if (QUOTAS_TIMER) { clearInterval(QUOTAS_TIMER); QUOTAS_TIMER = null; }
  QUOTAS_INFLIGHT = false;
}

function _agentEngineKey(a) {
  const id = String(a?.id || "").toLowerCase();
  const name = String(a?.name || "").toLowerCase();
  const eng = String(a?.engine || "").toLowerCase();
  if (id.eng.includes("claude")) return "claude";
  if (id.includes("agy") || name.includes("antigravity") || eng.includes("gemini")) return "antigravity";
  return null;
}

function _applyRosterQuotas() {
  const agents = CONFIG?.agents || [];
  agents.forEach((a, idx) => {
    const key = _agentEngineKey(a);
    const pctEl = document.getElementById(`agQuotaPct-${idx}`);
    const barEl = document.getElementById(`agQuotaBar-${idx}`);
    const subEl = document.getElementById(`agQuotaSub-${idx}`);
    if (!pctEl || !barEl || !subEl) return;
    if (!key) {
      pctEl.textContent = "Local / Free";
      barEl.style.width = "0%";
      subEl.textContent = "No cloud quota";
      return;
    }
    const q = LIVE_QUOTAS[key];
    const w = q?.seven_day;
    const f = q?.five_hour;
    if (w && w.pct != null) {
      const p = Math.round(Number(w.pct));
      pctEl.textContent = `${p}%`;
      barEl.style.width = `${Math.min(100, Math.max(0, p))}%`;
      subEl.textContent = (f && f.pct != null)
        ? `5-hour window: ${Math.round(Number(f.pct))}% used · Live`
        : "Live from Core";
    } else {
      pctEl.textContent = "—";
      barEl.style.width = "0%";
      subEl.textContent = "Syncing from Live Core…";
    }
  });
}

window.addEventListener("message", (ev) => {
  if (ev.origin !== location.origin) return;
  const d = ev.data;
  if (!d || d.type !== "mbl-usage" || !d.usage || !d.usage.engine) return;
  LIVE_QUOTAS[d.usage.engine] = { ...d.usage, updatedAt: Date.now() / 1000 };
  if (ACTIVE_TAB === "agents" && AGENTS_SUBTAB === "roster") {
    _applyRosterQuotas();
    const tsEl = $("#qUpdated");
    if (tsEl) tsEl.textContent = `Live · ${new Date().toTimeString().slice(0, 8)}`;
  }
});

/* ───────── PC Terminal (phone / remote only) ─────────
   One non-interactive PowerShell command at a time (up to 3 at once) on the PC, via /api/term/*.
   Output is streamed live and written with textContent only. Every command is audit-logged server-side. */
async function renderTerminal(area) {
  const st = await apiGet("/api/term/state");
  if (!st.ok) { area.textContent = st.error || "Terminal unavailable"; return; }
  if (!st.pinSet) return renderPinScreen(area, "setup", () => renderTerminalBody(area));
  if (!st.unlocked) return renderPinScreen(area, "unlock", () => renderTerminalBody(area));
  return renderTerminalBody(area);
}

function renderPinScreen(area, mode, onDone) {
  closeStreams();
  const setup = mode === "setup";
  area.innerHTML = `
    <div class="card pin-card">
      <div class="card-title">${setup ? "Set a PIN" : "PIN locked"}</div>
      <div class="muted">${setup
        ? "Live Core and the terminal can run commands on your PC, so they share one PIN (6 to 12 digits). It's stored only as a salted hash on the PC. You'll enter it when you open these tabs."
        : "Enter your PIN to open this tab (Live Core and terminal share it). It re-locks after 15 idle minutes."}</div>
      <form id="pinForm" class="stack">
        <input type="password" id="pinA" inputmode="numeric" pattern="[0-9]*" maxlength="12" autocomplete="off" placeholder="${setup ? "New PIN" : "PIN"}" required />
        ${setup ? '<div class="muted">One-time setup code: open %LOCALAPPDATA%\\MBLCommandCenter\\pin-setup-code.txt on the PC.</div><input type="text" id="pinCode" autocomplete="off" autocapitalize="off" maxlength="16" placeholder="Setup code from the PC" required />' : ""}
        ${setup ? '<input type="password" id="pinB" inputmode="numeric" pattern="[0-9]*" maxlength="12" autocomplete="off" placeholder="Repeat PIN" required />' : ""}
        <button type="submit" class="btn btn-primary">${setup ? "Set PIN and open terminal" : "Unlock"}</button>
        <div class="muted" id="pinMsg"></div>
      </form>
    </div>`;
  $("#pinForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const msg = $("#pinMsg");
    const a = $("#pinA").value;
    if (setup && a !== $("#pinB").value) { msg.textContent = "PINs don't match."; return; }
    const res = await apiPost(setup ? "/api/term/setpin" : "/api/term/unlock", { pin: a, code: setup ? $("#pinCode").value.trim() : undefined });
    if (res.ok) return onDone ? onDone() : renderTerminalBody(area);
    msg.textContent = res.error || "Could not unlock";
    $("#pinA").value = "";
    if ($("#pinB")) $("#pinB").value = "";
  });
}

async function renderTerminalBody(area) {
  area.innerHTML = `
    <div class="term-shell">
      <div class="muted">Runs on the PC as you. Non-interactive PowerShell (no prompts, no full-screen programs). Every command is logged.</div>
      <input type="text" id="termCwd" placeholder="Working folder (blank = your home folder)" autocomplete="off" />
      <textarea id="termCmd" rows="3" placeholder="PowerShell command..." autocomplete="off" autocapitalize="off" spellcheck="false"></textarea>
      <div class="row">
        <button type="button" class="btn btn-primary" id="termRun">Run</button>
        <button type="button" class="btn btn-outline" id="termStop">Stop</button>
        <button type="button" class="btn btn-outline" id="termClear">Clear</button>
        <button type="button" class="btn btn-outline" id="termLock">Lock</button>
        <span class="pill pill-cyan" id="termPill">idle</span>
      </div>
      <details class="term-pin-change">
        <summary class="muted">Change PIN</summary>
        <form id="pinChangeForm" class="stack">
          <input type="password" id="pinOld" inputmode="numeric" pattern="[0-9]*" maxlength="12" autocomplete="off" placeholder="Current PIN" required />
          <input type="password" id="pinNew" inputmode="numeric" pattern="[0-9]*" maxlength="12" autocomplete="off" placeholder="New PIN (6 to 12 digits)" required />
          <button type="submit" class="btn btn-sm btn-outline">Change PIN</button>
        </form>
      </details>
      <pre class="term-out" id="termOut"></pre>
      <div class="card-title">Recent runs</div>
      <div class="stack" id="termRuns"></div>
    </div>`;

  const out = $("#termOut");
  const pill = $("#termPill");
  let currentId = null;
  const setPill = (t, c) => { pill.textContent = t; pill.className = `pill ${c}`; };

  function append(text) {
    const stick = out.scrollHeight - out.scrollTop - out.clientHeight < 60;
    out.appendChild(document.createTextNode(text));
    if (stick) out.scrollTop = out.scrollHeight;
  }

  function attach(id) {
    if (TERM_ES) { TERM_ES.close(); TERM_ES = null; }
    currentId = id;
    out.textContent = "";
    setPill("running", "pill-warn");
    const es = new EventSource(`/api/term/stream?id=${encodeURIComponent(id)}`);
    TERM_ES = es;
    es.addEventListener("out", (ev) => { try { append(JSON.parse(ev.data)); } catch (e) { /* ignore bad frame */ } });
    es.addEventListener("exit", (ev) => {
      let info = {};
      try { info = JSON.parse(ev.data); } catch (e) { /* ignore */ }
      es.close();
      if (TERM_ES === es) TERM_ES = null;
      const ok = info.status === "done" && info.code === 0;
      setPill(`${info.status || "done"} (exit ${info.code})`, ok ? "pill-ok" : "pill-danger");
      if (info.truncated) append("\n[output truncated at 1 MB]\n");
      loadRuns();
    });
    // EventSource would retry forever after the server closes; a finished run ends via the exit event above.
    es.onerror = () => { if (es.readyState === EventSource.CLOSED) setPill("disconnected", "pill-warn"); };
  }

  async function loadRuns() {
    const r = await apiGet("/api/term/runs");
    if (r.locked) return renderTerminal(area);
    const box = $("#termRuns");
    box.replaceChildren();
    if (!r.ok) { box.textContent = r.error || "Could not load runs"; return; }
    if (!(r.runs || []).length) { const m = document.createElement("div"); m.className = "muted"; m.textContent = "No runs yet."; box.appendChild(m); return; }
    r.runs.forEach((run) => {
      const row = document.createElement("div");
      row.className = "row term-run";
      const label = document.createElement("div");
      label.className = "term-run-label";
      label.textContent = `${run.started}  [${run.status}${run.code != null ? " " + run.code : ""}]  ${run.cmd}`;
      const view = document.createElement("button");
      view.type = "button"; view.className = "btn btn-sm btn-outline"; view.textContent = "View";
      view.addEventListener("click", () => attach(run.id));
      const again = document.createElement("button");
      again.type = "button"; again.className = "btn btn-sm btn-outline"; again.textContent = "Reuse";
      again.addEventListener("click", () => { $("#termCmd").value = run.cmd; $("#termCwd").value = run.cwd || ""; });
      row.append(label, view, again);
      box.appendChild(row);
    });
  }

  $("#termRun").addEventListener("click", async () => {
    const cmd = $("#termCmd").value.trim();
    if (!cmd) { setPill("type a command first", "pill-warn"); return; }
    setPill("starting...", "pill-warn");
    let res;
    try {
      res = await apiPost("/api/term/run", { cmd, cwd: $("#termCwd").value.trim() });
    } catch (err) {
      out.textContent = "";
      append(`[could not run] ${err && err.message ? err.message : err}
`);
      setPill("not started", "pill-danger");
      return;
    }
    if (res.locked) return renderTerminal(area);
    if (!res.ok) {
      // keep the reason on screen (a toast vanishes in 3 seconds)
      out.textContent = "";
      append(`[could not run] ${res.error || "request failed"}
`);
      setPill("not started", "pill-danger");
      return;
    }
    attach(res.id);
    loadRuns();
  });
  $("#termStop").addEventListener("click", async () => {
    if (!currentId) return;
    await apiPost("/api/term/stop", { id: currentId });
  });
  $("#termClear").addEventListener("click", () => { out.textContent = ""; });
  $("#termLock").addEventListener("click", async () => {
    if (TERM_ES) { TERM_ES.close(); TERM_ES = null; }
    await apiPost("/api/term/lock", {});
    renderTerminal(area);
  });
  $("#pinChangeForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const res = await apiPost("/api/term/changepin", { old: $("#pinOld").value, new: $("#pinNew").value });
    if (res.locked) return renderTerminal(area);
    showToast(res.ok ? "PIN changed." : (res.error || "Could not change PIN"));
    $("#pinOld").value = ""; $("#pinNew").value = "";
    if (res.ok) $("#pinChangeForm").closest("details").open = false;
  });
  loadRuns();
}

async function renderPriorities(area) {
  const data = await apiGet("/api/priorities");
  const availList = data.availableDates || [];
  const availSet = new Set(availList);
  const now = new Date();
  const pad2 = (n) => String(n).padStart(2, "0");
  const todayStr = `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`;
  let selectedDate = data.latestDate || todayStr;
  const [initY, initM] = selectedDate.split("-").map(Number);
  let viewYear = initY || now.getFullYear();
  let viewMonth = (initM ? initM - 1 : now.getMonth()); // 0-indexed
  const startMin = matchMedia("(max-width: 900px)").matches; // phones open with the cards minimized
  let calCollapsed = startMin;
  let noteCollapsed = startMin;
  let prioCollapsed = startMin;

  const MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December"
  ];

  area.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="card-header">
          <div class="card-title">Active Priorities (Obsidian Vault)</div>
          <div style="display:flex;align-items:center;gap:6px">
            <span class="pill ${data.vaultExists ? "pill-ok" : "pill-warn"}">${data.vaultExists ? "Vault Synced" : "Path Not Found"}</span>
            <button type="button" class="btn btn-outline btn-sm" id="prioToggleBtn">Minimize</button>
          </div>
        </div>
        <div class="md-view" id="prioBody">${escapeHtml(data.prioritiesMd || "No Active Priorities.md found.")}</div>
      </div>

      <div class="stack">
        <div class="card">
          <div class="card-header">
            <div class="card-title">Daily Notes Calendar <span class="pill pill-cyan">${availList.length} days</span></div>
            <div style="display:flex;align-items:center;gap:6px">
              <button type="button" class="btn btn-outline btn-sm" id="calLatestBtn">Latest</button>
              <button type="button" class="btn btn-outline btn-sm" id="calToggleBtn">Minimize</button>
            </div>
          </div>
          <div id="calBody" class="stack">
            <div class="row">
              <div class="cal-nav">
                <button type="button" class="btn btn-outline btn-sm" id="calPrevBtn" aria-label="Previous month">&lsaquo;</button>
                <div class="cal-month" id="calMonthLabel"></div>
                <button type="button" class="btn btn-outline btn-sm" id="calNextBtn" aria-label="Next month">&rsaquo;</button>
              </div>
              <span class="muted">Dot = note available</span>
            </div>
            <div class="cal-weekdays">
              <span>Sun</span><span>Mon</span><span>Tue</span><span>Wed</span><span>Thu</span><span>Fri</span><span>Sat</span>
            </div>
            <div class="cal-grid" id="calGrid"></div>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <div class="card-title" id="dailyNoteTitle">${escapeHtml(selectedDate)}.md</div>
            <div style="display:flex;align-items:center;gap:6px">
              <span class="pill" id="dailyNoteMod">—</span>
              <button type="button" class="btn btn-outline btn-sm" id="noteToggleBtn">Minimize</button>
            </div>
          </div>
          <div class="md-view" id="dailyNoteBody">Loading daily note...</div>
        </div>
      </div>
    </div>
  `;

  function drawCalendar() {
    $("#calMonthLabel").textContent = `${MONTHS[viewMonth]} ${viewYear}`;
    const firstDow = new Date(viewYear, viewMonth, 1).getDay();
    const daysInMonth = new Date(viewYear, viewMonth + 1, 0).getDate();
    const cells = [];
    for (let i = 0; i < firstDow; i++) {
      cells.push(`<div class="cal-day empty"></div>`);
    }
    for (let d = 1; d <= daysInMonth; d++) {
      const ds = `${viewYear}-${pad2(viewMonth + 1)}-${pad2(d)}`;
      const hasNote = availSet.has(ds);
      const cls = [
        "cal-day",
        hasNote ? "has-note" : "",
        ds === todayStr ? "today" : "",
        ds === selectedDate ? "selected" : ""
      ].filter(Boolean).join(" ");
      cells.push(
        `<button type="button" class="${cls}" data-date="${ds}" title="${hasNote ? `Open ${ds}.md` : `No note for ${ds}`}">
          <span>${d}</span>${hasNote ? `<i class="cal-dot"></i>` : ""}
        </button>`
      );
    }
    const grid = $("#calGrid");
    grid.innerHTML = cells.join("");
    grid.querySelectorAll("button.cal-day").forEach((btn) => {
      btn.addEventListener("click", () => selectDay(btn.dataset.date, true));
    });
  }

  async function selectDay(ds, expandNote = false) {
    selectedDate = ds;
    if (expandNote && noteCollapsed) {
      noteCollapsed = false;
      $("#dailyNoteBody").classList.remove("hidden");
      $("#noteToggleBtn").textContent = "Minimize";
    }
    drawCalendar();
    $("#dailyNoteTitle").textContent = `${ds}.md`;
    $("#dailyNoteMod").textContent = "Loading...";
    $("#dailyNoteBody").textContent = "Loading daily note...";
    try {
      const res = await apiGet(`/api/daily-note?date=${encodeURIComponent(ds)}`);
      if (selectedDate !== ds) return;
      if (res.ok && res.exists) {
        $("#dailyNoteTitle").textContent = res.name || `${ds}.md`;
        $("#dailyNoteMod").textContent = res.modified || "Saved";
        $("#dailyNoteBody").textContent = res.content || "(Empty note)";
      } else {
        $("#dailyNoteMod").textContent = "No note";
        $("#dailyNoteBody").textContent = `No daily note logged for ${ds}.`;
      }
    } catch {
      $("#dailyNoteMod").textContent = "Error";
      $("#dailyNoteBody").textContent = `Could not load daily note for ${ds}.`;
    }
  }

  $("#calPrevBtn").onclick = () => {
    viewMonth -= 1;
    if (viewMonth < 0) { viewMonth = 11; viewYear -= 1; }
    drawCalendar();
  };
  $("#calNextBtn").onclick = () => {
    viewMonth += 1;
    if (viewMonth > 11) { viewMonth = 0; viewYear += 1; }
    drawCalendar();
  };
  $("#calLatestBtn").onclick = () => {
    const target = data.latestDate || todayStr;
    const [y, m] = target.split("-").map(Number);
    viewYear = y;
    viewMonth = m - 1;
    selectDay(target, true);
  };
  $("#calToggleBtn").onclick = () => {
    calCollapsed = !calCollapsed;
    $("#calBody").classList.toggle("hidden", calCollapsed);
    $("#calToggleBtn").textContent = calCollapsed ? "Expand" : "Minimize";
  };
  $("#noteToggleBtn").onclick = () => {
    noteCollapsed = !noteCollapsed;
    $("#dailyNoteBody").classList.toggle("hidden", noteCollapsed);
    $("#noteToggleBtn").textContent = noteCollapsed ? "Expand" : "Minimize";
  };
  $("#prioToggleBtn").onclick = () => {
    prioCollapsed = !prioCollapsed;
    $("#prioBody").classList.toggle("hidden", prioCollapsed);
    $("#prioToggleBtn").textContent = prioCollapsed ? "Expand" : "Minimize";
  };

  if (startMin) {
    for (const [body, btn] of [["#calBody", "#calToggleBtn"], ["#dailyNoteBody", "#noteToggleBtn"], ["#prioBody", "#prioToggleBtn"]]) {
      $(body).classList.add("hidden");
      $(btn).textContent = "Expand";
    }
  }
  drawCalendar();
  await selectDay(selectedDate, false);
}

async function renderAgents(area) {
  const agents = CONFIG.agents || [];
  const compute = CONFIG.compute || [];

  const cards = agents.map((a, idx) => `
    <div class="card">
      <div class="card-header">
        <div>
          <div class="card-title">${escapeHtml(a.name)} <span class="pill pill-accent">${escapeHtml(a.signature)}</span></div>
          <div class="muted">${escapeHtml(a.engine)} &bull; ${escapeHtml(a.scope)}</div>
        </div>
        <span class="pill ${a.status === "online" ? "pill-ok" : "pill-cyan"}">${escapeHtml(a.status)}</span>
      </div>
      <div>${escapeHtml(a.role)}</div>
      <div class="stack">
        <div class="row"><span class="muted">Weekly Quota Used</span><strong id="agQuotaPct-${idx}">—</strong></div>
        <div class="meter-bar"><div class="meter-fill" id="agQuotaBar-${idx}" style="width:0%"></div></div>
        <div class="muted" id="agQuotaSub-${idx}" style="font-size:12px">Checking live usage…</div>
      </div>
      <div class="row">
        <button type="button" class="btn btn-outline btn-sm copy-agent-btn" data-idx="${idx}">Copy Identity Rules</button>
      </div>
    </div>
  `).join("");

  const compHtml = compute.map((c) => {
    const used = Number(c.used) || 0, total = Number(c.total) || 0;
    const pct = total ? Math.round((used / total) * 100) : 0;
    return `
      <div class="card">
        <div class="row">
          <div class="card-title">${escapeHtml(c.name)}</div>
          <span class="pill pill-cyan">${used} / ${total} ${escapeHtml(c.unit)}</span>
        </div>
        <div class="meter-bar"><div class="meter-fill" style="width:${pct}%"></div></div>
      </div>
    `;
  }).join("");

  area.innerHTML = `
    <div class="row" style="margin-bottom:4px">
      <div class="core-subtabs">
        <button type="button" class="btn btn-sm btn-outline agents-sub-btn" data-sub="live">Live Core (Brain &amp; Chat)</button>
        <button type="button" class="btn btn-sm btn-primary agents-sub-btn" data-sub="roster">Roster &amp; Quotas</button>
      </div>
      <div style="display:flex;align-items:center;gap:8px">
        <span class="muted" id="qUpdated" style="font-size:12px">Live</span>
        <button type="button" class="btn btn-outline btn-sm" id="refreshQuotasBtn">Refresh Quotas</button>
      </div>
    </div>
    <div class="grid-3">${cards}</div>
    <div class="grid-2">
      <div class="stack">${compHtml}</div>
      <div class="card">
        <div class="card-title">Add Agent to Roster</div>
        <form id="addAgentForm" class="stack">
          <div class="form-grid">
            <input type="text" id="agName" placeholder="Display Name (e.g. Codex)" required />
            <input type="text" id="agSig" placeholder="Signature Tag (e.g. (Codex))" required />
            <input type="text" id="agEngine" placeholder="Engine / Model" required />
            <select id="agScope">
              <option value="Shared Workspace">Shared Workspace</option>
              <option value="Isolated Folder Only">Isolated Folder Only</option>
            </select>
          </div>
          <input type="text" id="agRole" placeholder="Role / Responsibility" required />
          <button type="submit" class="btn btn-primary">Add Agent</button>
        </form>
      </div>
    </div>
  `;

  area.querySelectorAll(".copy-agent-btn").forEach((btn) => {
    btn.addEventListener("click", () => copyAgentSnippet(Number(btn.dataset.idx)));
  });
  area.querySelectorAll(".agents-sub-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchAgentsSub(btn.dataset.sub));
  });

  async function pullLiveQuotas(force = false) {
    if (ACTIVE_TAB !== "agents" || AGENTS_SUBTAB !== "roster" || QUOTAS_INFLIGHT) return;
    QUOTAS_INFLIGHT = true;
    try {
      const q = await apiGet(force ? "/api/quotas?refresh=1" : "/api/quotas");
      if (ACTIVE_TAB !== "agents" || AGENTS_SUBTAB !== "roster") return;
      const eng = q?.engines || {};
      for (const k of Object.keys(eng)) {
        const cur = LIVE_QUOTAS[k];
        if (!cur || (eng[k]?.updatedAt || 0) >= (cur.updatedAt || 0)) {
          LIVE_QUOTAS[k] = eng[k];
        }
      }
      _applyRosterQuotas();
      const tsEl = $("#qUpdated");
      if (tsEl) tsEl.textContent = q?.timestamp ? `Live · ${q.timestamp}` : "Live";
    } catch {
      _applyRosterQuotas();
    } finally {
      QUOTAS_INFLIGHT = false;
    }
  }

  $("#refreshQuotasBtn").onclick = () => pullLiveQuotas(true);
  _applyRosterQuotas();
  await pullLiveQuotas(false);
  if (ACTIVE_TAB === "agents" && AGENTS_SUBTAB === "roster") {
    QUOTAS_TIMER = setInterval(() => pullLiveQuotas(false), 15000);
  }

  $("#addAgentForm").onsubmit = async (e) => {
    e.preventDefault();
    CONFIG.agents.push({
      id: $("#agName").value.toLowerCase().replace(/[^a-z0-9]+/g, "-"),
      name: $("#agName").value.trim(),
      signature: $("#agSig").value.trim(),
      engine: $("#agEngine").value.trim(),
      role: $("#agRole").value.trim(),
      scope: $("#agScope").value,
      quotaPct: 0,
      status: "standby"
    });
    await apiPost("/api/config", CONFIG);
    showToast("Agent added to roster!");
    renderAgents(area);
  };
}

window.copyAgentSnippet = (idx) => {
  const a = CONFIG.agents[idx];
  const snippet = `# Agent Identity Rules — ${a.name} ${a.signature}\n- Display Name: ${a.name}\n- Signature Tag: ${a.signature} (always sign workspace/vault notes)\n- Role: ${a.role}\n- Workspace Scope: ${a.scope}\n- Protocol: Append cleanly to shared Markdown notes; never overwrite another agent's signed entries.\n- Peer Review: Only run peer reviews when explicitly triggered via /peer-review (max 2 rounds).`;
  openTextModal(`Identity Snippet — ${a.name}`, snippet);
};

async function renderProjects(area) {
  const projects = CONFIG.projects || [];
  area.innerHTML = `
    <div class="grid-2">
      ${projects.map((p) => `
        <div class="card">
          <div class="card-header">
            <div class="card-title">${escapeHtml(p.name)}</div>
            <span class="pill pill-accent">${escapeHtml(p.status)}</span>
          </div>
          <div class="muted">${escapeHtml(p.repo)} &bull; <code>${escapeHtml(p.path)}</code></div>
          <div>${escapeHtml(p.summary)}</div>
          <div class="muted"><strong>Next:</strong> ${escapeHtml(p.nextAction)}</div>
          <div class="row">
            <button type="button" class="btn btn-secondary btn-sm handoff-btn" data-pid="${escapeHtml(p.id)}">1-Click Handoff Card</button>
          </div>
        </div>
      `).join("")}
    </div>
  `;

  area.querySelectorAll(".handoff-btn").forEach((btn) => {
    btn.addEventListener("click", () => openHandoff(btn.dataset.pid));
  });
}

window.openHandoff = async (pid) => {
  const res = await apiGet(`/api/handoff/${encodeURIComponent(pid)}`);
  if (res.ok) openTextModal(`Handoff Card — ${res.project}`, res.markdown);
};

async function renderReviews(area) {
  const data = await apiGet("/api/reviews");
  const tickets = data.tickets || [];

  area.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="card-header">
          <div class="card-title">Create Peer Review Ticket</div>
          <span class="pill pill-cyan">Explicit Trigger Only</span>
        </div>
        <div class="muted">Queue folder: <code>${escapeHtml(data.queueDir)}</code>. Zero background token burn — reviewers only inspect when you run <code>/peer-review</code>.</div>
        <form id="newReviewForm" class="stack">
          <input type="text" id="revProject" placeholder="Project name (e.g. mbl-command-center)" required />
          <div class="form-grid">
            <input type="text" id="revAuthor" value="agy" placeholder="Author agent" required />
            <input type="text" id="revReviewer" value="" placeholder="Reviewer agent" required />
          </div>
          <input type="text" id="revFiles" placeholder="Changed files (e.g. server.py, static/app.js)" />
          <textarea id="revSummary" rows="3" placeholder="What changed, tests run, and specific areas to audit..."></textarea>
          <button type="submit" class="btn btn-primary">Queue Review Ticket</button>
        </form>
      </div>

      <div class="stack">
        ${tickets.length ? tickets.map((t) => {
          const pillCls = t.status === "approved" ? "pill-ok" : (t.status === "changes_requested" ? "pill-danger" : "pill-warn");
          return `
          <div class="card">
            <div class="card-header">
              <div class="card-title">${escapeHtml(t.project)}</div>
              <span class="pill ${pillCls}">${escapeHtml(t.status)}</span>
            </div>
            <div class="muted">${escapeHtml(t.author)} &rarr; ${escapeHtml(t.reviewer)} &bull; ${escapeHtml(t.modified)}</div>
            <div class="md-view" style="max-height:200px">${escapeHtml(t.content)}</div>
            <div class="row">
              <button type="button" class="btn btn-secondary btn-sm peer-trigger-btn" data-path="${escapeHtml(t.fullPath || t.filename)}" data-reviewer="${escapeHtml(t.reviewer)}">Copy /peer-review Command</button>
            </div>
          </div>
        `;
        }).join("") : `<div class="card"><div class="muted">No peer review tickets in queue yet. Create one on the left to test the zero copy-paste workflow!</div></div>`}
      </div>
    </div>
  `;

  area.querySelectorAll(".peer-trigger-btn").forEach((btn) => {
    btn.addEventListener("click", () => copyPeerTrigger(btn.dataset.path, btn.dataset.reviewer));
  });

  $("#newReviewForm").onsubmit = async (e) => {
    e.preventDefault();
    await apiPost("/api/reviews", {
      project: $("#revProject").value,
      author: $("#revAuthor").value,
      reviewer: $("#revReviewer").value,
      files: $("#revFiles").value,
      summary: $("#revSummary").value
    });
    showToast("Review ticket queued in .agent-review/!");
    renderReviews(area);
  };
}

window.copyPeerTrigger = (fullPath, reviewer) => {
  const cmd = `/peer-review ${fullPath}\n(Inspect actual files & git diff — evidence only — append findings and update status.)`;
  openTextModal(`Trigger ${reviewer} Peer Review`, cmd);
};

async function renderSkills(area) {
  const data = await apiGet("/api/skills");
  const radar = data.radar || {};
  const pills = (arr, cls) => (arr || []).map((x) => `<span class="pill ${cls}">${escapeHtml(x)}</span>`).join("") || `<span class="muted">None</span>`;

  area.innerHTML = `
    <div class="card">
      <div class="card-title">Optional Skills</div>
      <div class="muted">Nothing is added until you press Add. Skills work with agents that can read files and run commands; a plain API-key model in chat can't use them. Credits and licenses: <code>skills/CREDITS.md</code>.</div>
      <div class="stack">
        ${(data.bundled || []).map((b) => `
          <div class="row" style="border-bottom:1px solid var(--border);padding-bottom:6px">
            <strong>${escapeHtml(b.name)}</strong>
            <span class="muted" style="flex:1">${escapeHtml(b.description || "")}</span>
            <button class="btn btn-sm ${b.added ? "btn-outline" : "btn-primary"}" data-skill="${escapeHtml(b.name)}" ${b.added ? "disabled" : ""}>${b.added ? "Added" : "Add"}</button>
          </div>
        `).join("")}
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-title">Installed Skills (${(data.installed || []).length})</div>
        <div class="stack">
          ${(data.installed || []).map((s) => `
            <div class="row" style="border-bottom:1px solid var(--border);padding-bottom:6px">
              <strong>${escapeHtml(s.name)}</strong>
              <span class="muted">${escapeHtml(s.description || "Installed")}</span>
            </div>
          `).join("") || `<div class="muted">No installed skills detected.</div>`}
        </div>
      </div>

      <div class="card">
        <div class="card-title">1-In / 1-Out Radar</div>
        <div><div class="muted" style="margin-bottom:6px">Parked</div><div class="tag-wrap">${pills(radar.parked, "pill-warn")}</div></div>
        <div><div class="muted" style="margin-bottom:6px">Skipped</div><div class="tag-wrap">${pills(radar.skipped, "")}</div></div>
      </div>
    </div>

    <div class="card">
      <div class="card-title">Cloud GPU Compute Radar</div>
      <div class="grid-3">
        ${(radar.cloudGpu || []).map((g) => `
          <div class="card" style="background:var(--bg)">
            <div class="card-title">${escapeHtml(g.name)}</div>
            <span class="pill pill-cyan">${escapeHtml(g.tier)}</span>
            <div class="muted">${escapeHtml(g.bestFor)}</div>
          </div>
        `).join("")}
      </div>
    </div>
  `;
  area.querySelectorAll("button[data-skill]").forEach((btn) => {
    btn.onclick = async () => {
      btn.disabled = true;
      const res = await apiPost("/api/skills/add", { name: btn.dataset.skill });
      if (!res.ok) { btn.disabled = false; alert(res.error || "Could not add the skill"); return; }
      renderSkills(area);
    };
  });
}

async function renderLeads(area) {
  const data = await apiGet("/api/leads");
  const docs = data.docs || [];
  if (!docs.length) {
    area.innerHTML = `<div class="card"><div class="muted">No lead documents found in <code>${escapeHtml(data.leadsDir)}</code>.</div></div>`;
    return;
  }
  area.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div class="card-title">Local Leads &amp; Pricing Intel</div>
        <div class="tag-wrap" id="leadDocTabs">
          ${docs.map((d, i) => `<button class="btn btn-sm ${i === 0 ? "btn-primary" : "btn-outline"}" data-idx="${i}">${escapeHtml(d.name)}</button>`).join("")}
        </div>
      </div>
      <div class="md-view" id="leadDocView" style="max-height:62vh">${escapeHtml(docs[0].content)}</div>
    </div>
  `;
  document.querySelectorAll("#leadDocTabs button").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll("#leadDocTabs button").forEach((b) => b.className = "btn btn-sm btn-outline");
      btn.className = "btn btn-sm btn-primary";
      $("#leadDocView").textContent = docs[Number(btn.dataset.idx)].content;
    };
  });
}

async function renderVitals(area) {
  area.innerHTML = `
    <div class="grid-4">
      <div class="card">
        <div class="muted">CPU Load</div>
        <div class="stat-value" id="vCpu">—</div>
      </div>
      <div class="card">
        <div class="muted">System RAM</div>
        <div class="stat-value" id="vRam">—</div>
        <div class="meter-bar" id="vRamWrap" style="display:none"><div class="meter-fill" id="vRamBar" style="width:0%"></div></div>
      </div>
      <div class="card">
        <div class="muted" id="vGpuName">GPU</div>
        <div class="stat-value" id="vGpuTemp">—</div>
        <div class="muted" id="vGpuSub"></div>
      </div>
      <div class="card">
        <div class="muted">Storage Drives</div>
        <div id="vDisks"><div class="muted">Loading...</div></div>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-header">
          <div class="card-title">Local Agent &amp; Bot Services</div>
          <div style="display:flex;align-items:center;gap:8px">
            <span class="muted" id="vUpdated" style="font-size:12px">Live</span>
            <button type="button" class="btn btn-outline btn-sm" id="refreshVitalsBtn">Refresh</button>
          </div>
        </div>
        <div class="stack" id="vServices"><div class="muted">Loading live processes...</div></div>
      </div>

      <div class="card">
        <div class="card-header">
          <div class="card-title">Safe PC Cleanup (Read-Only Scan)</div>
          <button class="btn btn-secondary btn-sm" id="runCleanupScanBtn">Run Safe Scan</button>
        </div>
        <div class="muted">Strictly read-only inspection of temp &amp; browser caches. Zero files deleted automatically.</div>
        <div id="cleanupResult" class="stack"></div>
      </div>
    </div>
  `;

  async function updateVitals() {
    if (ACTIVE_TAB !== "vitals" || VITALS_INFLIGHT) return;
    VITALS_INFLIGHT = true;
    try {
      const v = await apiGet("/api/vitals");
      if (ACTIVE_TAB !== "vitals") return;
      const gpu = v.gpu;
      const ram = v.ram;

      const cpuEl = $("#vCpu");
      if (!cpuEl) return;
      cpuEl.textContent = v.cpuPct != null ? `${v.cpuPct}%` : "N/A";
      $("#vRam").textContent = ram ? `${ram.usedGb} / ${ram.totalGb} GB` : "N/A";
      const ramWrap = $("#vRamWrap");
      if (ram) {
        ramWrap.style.display = "";
        $("#vRamBar").style.width = `${ram.pct}%`;
      } else {
        ramWrap.style.display = "none";
      }
      $("#vGpuName").textContent = gpu ? gpu.name : "GPU";
      $("#vGpuTemp").textContent = gpu && gpu.tempC != null ? `${gpu.tempC}°C` : "N/A";
      $("#vGpuSub").textContent = gpu && gpu.vramUsedMb != null
        ? `VRAM: ${gpu.vramUsedMb} / ${gpu.vramTotalMb} MB (${gpu.utilPct ?? "?"}%)`
        : "";
      $("#vDisks").innerHTML = (v.disks || []).map((d) => `
        <div class="row"><strong>${escapeHtml(d.drive)}</strong><span class="muted">${d.freeGb} GB free (${d.pct}%)</span></div>
      `).join("");
      $("#vServices").innerHTML = (v.services || []).map((s) => {
        const ramLabel = s.online && s.ramMb != null ? `<span class="muted" style="margin-right:8px">${Number(s.ramMb).toFixed(1)} MB</span>` : "";
        return `
          <div class="row" style="padding:6px 0;border-bottom:1px solid var(--border)">
            <span><span class="dot ${s.online ? "dot-ok" : "dot-off"}"></span> &nbsp;${escapeHtml(s.name)}</span>
            <span>${ramLabel}<span class="pill ${s.online ? "pill-ok" : "pill-danger"}">${s.online ? "RUNNING" : "OFFLINE"}</span></span>
          </div>
        `;
      }).join("");
      $("#vUpdated").textContent = v.timestamp ? `Live · ${v.timestamp}` : "Live";
    } catch {
      // keep last known snapshot on transient poll errors
    } finally {
      VITALS_INFLIGHT = false;
    }
  }

  $("#refreshVitalsBtn").onclick = () => updateVitals();

  $("#runCleanupScanBtn").onclick = async () => {
    $("#cleanupResult").innerHTML = `<div class="muted">Scanning cache folders...</div>`;
    const scan = await apiGet("/api/cleanup-scan");
    const estLabel = scan.partial ? `Partial estimate (at least ${scan.totalMb} MB, Read-Only)` : `Total reclaimable estimate: ${scan.totalMb} MB (Read-Only)`;
    $("#cleanupResult").innerHTML = `
      <div class="pill pill-cyan">${escapeHtml(estLabel)}</div>
      ${(scan.targets || []).map((t) => `
        <div class="row" style="border-bottom:1px solid var(--border);padding:4px 0">
          <span>${escapeHtml(t.label)}</span>
          <strong>${t.partial ? `&ge; ${t.sizeMb}` : t.sizeMb} MB</strong>
        </div>
      `).join("")}
    `;
  };

  await updateVitals();
  if (ACTIVE_TAB === "vitals") {
    VITALS_TIMER = setInterval(updateVitals, 3000);
  }
}

/* Settings Modal */
function openSettingsModal() {
  $("#cfgBrandName").value = CONFIG.brand?.name || "";
  $("#cfgBrandSub").value = CONFIG.brand?.subtitle || "";
  const c = CONFIG.theme?.colors || PRESETS["mbl-ember"].colors;
  $("#colBg").value = c.bg;
  $("#colSurface").value = c.surface;
  $("#colBorder").value = c.border;
  $("#colAccent").value = c.accent;
  $("#colAccent2").value = c.accent2;
  $("#colText").value = c.text;
  $("#colMuted").value = c.muted;

  const bg = CONFIG.theme?.background || {};
  const dim = Number(bg.dim ?? 55);
  const blur = Number(bg.blur ?? 0);
  $("#bgDimRange").value = dim;
  $("#bgDimVal").textContent = dim;
  $("#bgBlurRange").value = blur;
  $("#bgBlurVal").textContent = blur;
  $("#bgFileInput").value = "";
  $("#bgCropWrap").classList.add("hidden");
  $("#bgStatus").textContent = bg.enabled ? "Custom background active on non-Live-Core tabs." : "No custom background set.";

  // Interactive cropper state (pan + zoom matched to the real tab viewport aspect ratio)
  const cropCanvas = $("#bgCropCanvas");
  const cropCtx = cropCanvas.getContext("2d");
  const crop = { img: null, mime: "image/jpeg", zoom: 1, ox: 0, oy: 0, dragging: false, sx: 0, sy: 0, sox: 0, soy: 0 };

  function targetAspect() {
    const w = Math.max(400, window.innerWidth - (window.innerWidth > 900 ? 248 : 0));
    const h = Math.max(300, window.innerHeight - 64);
    return Math.max(0.65, Math.min(2.35, w / h));
  }

  function sizeCropCanvas() {
    const ar = targetAspect();
    cropCanvas.width = 640;
    cropCanvas.height = Math.round(640 / ar);
  }

  function clampCrop() {
    if (!crop.img) return;
    const cw = cropCanvas.width;
    const ch = cropCanvas.height;
    const base = Math.max(cw / crop.img.naturalWidth, ch / crop.img.naturalHeight);
    const scale = base * crop.zoom;
    const dw = crop.img.naturalWidth * scale;
    const dh = crop.img.naturalHeight * scale;
    const maxOx = Math.max(0, (dw - cw) / 2);
    const maxOy = Math.max(0, (dh - ch) / 2);
    crop.ox = Math.max(-maxOx, Math.min(maxOx, crop.ox));
    crop.oy = Math.max(-maxOy, Math.min(maxOy, crop.oy));
  }

  function drawCrop() {
    if (!crop.img) return;
    clampCrop();
    const cw = cropCanvas.width;
    const ch = cropCanvas.height;
    const base = Math.max(cw / crop.img.naturalWidth, ch / crop.img.naturalHeight);
    const scale = base * crop.zoom;
    const dw = crop.img.naturalWidth * scale;
    const dh = crop.img.naturalHeight * scale;
    const x = (cw - dw) / 2 + crop.ox;
    const y = (ch - dh) / 2 + crop.oy;
    cropCtx.clearRect(0, 0, cw, ch);
    cropCtx.drawImage(crop.img, x, y, dw, dh);
    $("#bgZoomRange").value = Math.round(crop.zoom * 100);
    $("#bgZoomVal").textContent = `${Math.round(crop.zoom * 100)}%`;
  }

  function setZoom(nextZoom) {
    if (!crop.img) return;
    const clamped = Math.max(1, Math.min(3, nextZoom));
    const ratio = clamped / crop.zoom;
    crop.zoom = clamped;
    crop.ox *= ratio;
    crop.oy *= ratio;
    drawCrop();
  }

  function exportCroppedDataUrl() {
    const outW = Math.min(1920, Math.max(1280, Math.round(cropCanvas.width * 2.5)));
    const outH = Math.round(outW * (cropCanvas.height / cropCanvas.width));
    const off = document.createElement("canvas");
    off.width = outW;
    off.height = outH;
    const octx = off.getContext("2d");
    const mult = outW / cropCanvas.width;
    const base = Math.max(cropCanvas.width / crop.img.naturalWidth, cropCanvas.height / crop.img.naturalHeight);
    const scale = base * crop.zoom * mult;
    const dw = crop.img.naturalWidth * scale;
    const dh = crop.img.naturalHeight * scale;
    const x = (outW - dw) / 2 + crop.ox * mult;
    const y = (outH - dh) / 2 + crop.oy * mult;
    octx.imageSmoothingEnabled = true;
    octx.imageSmoothingQuality = "high";
    octx.drawImage(crop.img, x, y, dw, dh);
    if (crop.mime === "image/png") {
      const pngUrl = off.toDataURL("image/png");
      if (pngUrl.length <= 15_000_000) return pngUrl;
    }
    return off.toDataURL("image/jpeg", 0.92);
  }

  $("#bgFileInput").onchange = () => {
    const file = $("#bgFileInput").files?.[0];
    if (!file) {
      crop.img = null;
      $("#bgCropWrap").classList.add("hidden");
      return;
    }
    if (!["image/png", "image/jpeg"].includes(file.type)) {
      showToast("Only PNG or JPG images are supported.");
      $("#bgFileInput").value = "";
      return;
    }
    if (file.size > 25_000_000) {
      showToast("Source image is too large (max 25 MB).");
      $("#bgFileInput").value = "";
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const img = new Image();
      img.onload = () => {
        crop.img = img;
        crop.mime = file.type;
        crop.zoom = 1;
        crop.ox = 0;
        crop.oy = 0;
        sizeCropCanvas();
        $("#bgCropWrap").classList.remove("hidden");
        drawCrop();
        $("#bgStatus").textContent = "Frame your image, then click Crop & Upload.";
      };
      img.onerror = () => showToast("Could not decode image.");
      img.src = reader.result;
    };
    reader.readAsDataURL(file);
  };

  cropCanvas.onpointerdown = (ev) => {
    if (!crop.img) return;
    crop.dragging = true;
    crop.sx = ev.clientX;
    crop.sy = ev.clientY;
    crop.sox = crop.ox;
    crop.soy = crop.oy;
    cropCanvas.classList.add("dragging");
    cropCanvas.setPointerCapture(ev.pointerId);
  };
  cropCanvas.onpointermove = (ev) => {
    if (!crop.dragging || !crop.img) return;
    const rect = cropCanvas.getBoundingClientRect();
    const rx = cropCanvas.width / (rect.width || 1);
    const ry = cropCanvas.height / (rect.height || 1);
    crop.ox = crop.sox + (ev.clientX - crop.sx) * rx;
    crop.oy = crop.soy + (ev.clientY - crop.sy) * ry;
    drawCrop();
  };
  const endDrag = () => {
    crop.dragging = false;
    cropCanvas.classList.remove("dragging");
  };
  cropCanvas.onpointerup = endDrag;
  cropCanvas.onpointercancel = endDrag;
  cropCanvas.onwheel = (ev) => {
    if (!crop.img) return;
    ev.preventDefault();
    const step = ev.deltaY < 0 ? 0.12 : -0.12;
    setZoom(crop.zoom + step);
  };

  $("#bgZoomRange").oninput = () => setZoom(Number($("#bgZoomRange").value) / 100);
  $("#bgZoomInBtn").onclick = () => setZoom(crop.zoom + 0.15);
  $("#bgZoomOutBtn").onclick = () => setZoom(crop.zoom - 0.15);
  $("#bgCropResetBtn").onclick = () => {
    if (!crop.img) return;
    crop.zoom = 1;
    crop.ox = 0;
    crop.oy = 0;
    drawCrop();
  };

  $("#bgDimRange").oninput = () => {
    $("#bgDimVal").textContent = $("#bgDimRange").value;
    CONFIG.theme.background = { ...(CONFIG.theme.background || {}), dim: Number($("#bgDimRange").value), blur: Number($("#bgBlurRange").value) };
    applyTheme(CONFIG);
  };
  $("#bgBlurRange").oninput = () => {
    $("#bgBlurVal").textContent = $("#bgBlurRange").value;
    CONFIG.theme.background = { ...(CONFIG.theme.background || {}), dim: Number($("#bgDimRange").value), blur: Number($("#bgBlurRange").value) };
    applyTheme(CONFIG);
  };
  $("#uploadBgBtn").onclick = async () => {
    if (!crop.img) { showToast("Pick a PNG or JPG file first."); return; }
    $("#bgStatus").textContent = "Cropping & uploading background...";
    const dataUrl = exportCroppedDataUrl();
    const res = await apiPost("/api/background", { dataUrl });
    if (res.ok) {
      CONFIG.theme.background = { ...(res.background || {}), dim: Number($("#bgDimRange").value), blur: Number($("#bgBlurRange").value) };
      applyTheme(CONFIG);
      $("#bgCropWrap").classList.add("hidden");
      $("#bgFileInput").value = "";
      crop.img = null;
      $("#bgStatus").textContent = "Custom background active on non-Live-Core tabs.";
      showToast("Cropped background saved!");
    } else {
      $("#bgStatus").textContent = res.error || "Upload failed.";
      showToast(res.error || "Upload failed.");
    }
  };
  $("#clearBgBtn").onclick = async () => {
    const res = await apiPost("/api/background", { clear: true });
    if (res.ok) {
      CONFIG.theme.background = res.background || { enabled: false, dim: Number($("#bgDimRange").value), blur: Number($("#bgBlurRange").value) };
      applyTheme(CONFIG);
      $("#bgFileInput").value = "";
      $("#bgCropWrap").classList.add("hidden");
      crop.img = null;
      $("#bgStatus").textContent = "No custom background set.";
      showToast("Custom background removed.");
    }
  };

  $("#presetButtons").innerHTML = Object.entries(PRESETS).map(([key, p]) =>
    `<button type="button" class="btn btn-outline btn-sm" data-preset="${key}">${escapeHtml(p.label)}</button>`
  ).join("");

  document.querySelectorAll("#presetButtons button").forEach((b) => {
    b.onclick = () => {
      const p = PRESETS[b.dataset.preset].colors;
      $("#colBg").value = p.bg;
      $("#colSurface").value = p.surface;
      $("#colBorder").value = p.border;
      $("#colAccent").value = p.accent;
      $("#colAccent2").value = p.accent2;
      $("#colText").value = p.text;
      $("#colMuted").value = p.muted;
      CONFIG.theme = { preset: b.dataset.preset, colors: { ...p }, background: CONFIG.theme?.background };
      applyTheme(CONFIG);
    };
  });

  $("#moduleToggles").innerHTML = Object.entries(MODULE_LABELS).map(([key, label]) => `
    <label class="toggle-item">
      <input type="checkbox" data-mod="${key}" ${CONFIG.modules?.[key] !== false ? "checked" : ""} />
      <span>${escapeHtml(label)}</span>
    </label>
  `).join("");

  $("#cfgCoreAutostart").checked = CONFIG.coreAutostart !== false;
  $("#addModuleBox").classList.toggle("hidden", IS_REMOTE);
  $("#settingsModal").classList.remove("hidden");
}

async function addModule() {
  const status = $("#addModuleStatus");
  const res = await apiPost("/api/modules/new", { name: $("#newModuleName").value });
  if (!res.ok) { status.textContent = res.error || "Couldn't add the module."; return; }
  await loadModules();
  const btn = document.querySelector(`.nav-item[data-tab="${res.id}"]`);
  if (btn) btn.onclick = () => renderTab(res.id);
  $("#moduleToggles").insertAdjacentHTML("beforeend",
    `<label class="toggle-item"><input type="checkbox" data-mod="${res.id}" checked /><span>${escapeHtml(MODULE_LABELS[res.id])}</span></label>`);
  $("#newModuleName").value = "";
  status.textContent = `Added. Its files are in ${res.path}`;
}

async function init() {
  CONFIG = await apiGet("/api/config");
  await loadModules();
  applyTheme(CONFIG);
  const cats = CONFIG.captureCategories;
  if (Array.isArray(cats) && cats.length) {
    $("#captureCategory").innerHTML = cats.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join("");
  }

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.onclick = () => renderTab(btn.dataset.tab);
  });

  $("#mobileMenuBtn").onclick = () => $("#sidebar").classList.toggle("open");
  $("#openSettingsBtn").onclick = openSettingsModal;
  $("#addModuleBtn").onclick = addModule;
  $("#openModulesBtn").onclick = () => apiPost("/api/modules/open", {});
  $("#closeSettingsBtn").onclick = () => $("#settingsModal").classList.add("hidden");
  $("#cancelSettingsBtn").onclick = () => $("#settingsModal").classList.add("hidden");
  $("#closeTextModalBtn").onclick = () => $("#textModal").classList.add("hidden");
  $("#copyTextModalBtn").onclick = async () => {
    await navigator.clipboard.writeText($("#textModalContent").textContent);
    showToast("Copied to clipboard!");
  };

  $("#saveSettingsBtn").onclick = async () => {
    CONFIG.brand.name = $("#cfgBrandName").value.trim() || "Monkey Brain Labz";
    CONFIG.brand.subtitle = $("#cfgBrandSub").value.trim() || "Command Center OS";
    CONFIG.theme.colors = {
      bg: $("#colBg").value,
      surface: $("#colSurface").value,
      surfaceAlt: $("#colSurface").value,
      border: $("#colBorder").value,
      accent: $("#colAccent").value,
      accent2: $("#colAccent2").value,
      text: $("#colText").value,
      muted: $("#colMuted").value
    };
    CONFIG.theme.background = {
      ...(CONFIG.theme.background || {}),
      dim: Number($("#bgDimRange").value),
      blur: Number($("#bgBlurRange").value)
    };
    CONFIG.modules = {};
    document.querySelectorAll("#moduleToggles input").forEach((cb) => {
      CONFIG.modules[cb.dataset.mod] = cb.checked;
    });
    CONFIG.coreAutostart = $("#cfgCoreAutostart").checked;
    applyTheme(CONFIG);
    await apiPost("/api/config", CONFIG);
    $("#settingsModal").classList.add("hidden");
    showToast("Theme & modules saved!");
  };

  $("#quickCaptureForm").onsubmit = async (e) => {
    e.preventDefault();
    const text = $("#captureInput").value.trim();
    if (!text) return;
    const res = await apiPost("/api/capture", {
      category: $("#captureCategory").value,
      text
    });
    if (res.ok) {
      $("#captureInput").value = "";
      showToast("Saved to Obsidian Inbox!");
    }
  };

  $("#subLiveCoreBtn").onclick = () => switchAgentsSub("live");
  $("#subRosterBtn").onclick = () => switchAgentsSub("roster");
  $("#bootCoreBtn").onclick = bootLiveCore;
  $("#bootCoreBigBtn").onclick = bootLiveCore;
  $("#stopCoreBtn").onclick = stopLiveCore;
  $("#reloadCoreBtn").onclick = () => syncLiveCore(true);

  renderTab(ACTIVE_TAB);
}

window.addEventListener("message", (ev) => {
  if (ev.origin !== location.origin || ev.data?.type !== "cchq-show") return;
  if (ev.source !== $("#cchqFrame")?.contentWindow) return;
  if (ACTIVE_TAB !== "agents" || AGENTS_SUBTAB !== "live") switchAgentsSub("live");
});

window.switchAgentsSub = (mode) => {
  AGENTS_SUBTAB = mode;
  renderTab("agents");
};

init();
