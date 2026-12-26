/* CCHQ front end: one page, two channels (chat + voice line), live vitals. */
(function () {
  const TOKEN = document.querySelector('meta[name="jos-token"]').content;
  const BASE = (document.querySelector('meta[name="jos-base"]') || {}).content || '';   // '' standalone, '/core' behind the command center
  window.JOS_BASE = BASE;
  const $ = (id) => document.getElementById(id);
  const orb = new window.Orb($('orb'));

  const S = {
    channel: 'chat', engine: 'claude', agyModel: '', agyModels: [], claudeModel: '', claudeModels: [], manual: 'auto',
    chat: { status: 'off' }, voice: { mode: 'off', ready: false, ptt: 'home' }, bus: { state: 'idle', level: 0, samples: [] },
    lastDelta: 0, lastTool: 0, error: 0, entries: new Map(), ptt: 'home',
  };

  // ── helpers ─────────────────────────────────────────────
  function post(url, body) {
    return fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-JOS-Token': TOKEN },
                        body: JSON.stringify(body || {}) })
      .then((r) => r.json().catch(() => ({}))).catch((e) => ({ error: String(e) }));
  }
  let toastT;
  function toast(msg, err) {
    const t = $('toast'); t.textContent = msg; t.className = 'show' + (err ? ' err' : '');
    clearTimeout(toastT); toastT = setTimeout(() => (t.className = ''), 4200);
  }
  const esc = (s) => s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  // markdown-lite: escape EVERYTHING first (model output is data, never markup), then add a few safe tags
  function md(src) {
    const blocks = String(src).split(/```/);
    return blocks.map((b, i) => {
      if (i % 2) return '<pre><code>' + esc(b.replace(/^[a-z]*\n/, '')) + '</code></pre>';
      let h = esc(b);
      h = h.replace(/^#{1,6} (.+)$/gm, '<h4>$1</h4>');
      h = h.replace(/\*\*(.+?)\*\*/g, '<b>$1</b>');
      h = h.replace(/`([^`\n]+)`/g, '<code>$1</code>');
      h = h.replace(/^(?:- |\* )(.+)$/gm, '<li>$1</li>').replace(/(<li>.*<\/li>\n?)+/g, (m) => '<ul>' + m.replace(/\n/g, '') + '</ul>');
      h = h.replace(/^\|(.+)\|$/gm, (m, row) => /^[\s|:-]+$/.test(row) ? '' :
            '<tr>' + row.split('|').map((c) => '<td>' + c.trim() + '</td>').join('') + '</tr>')
           .replace(/(<tr>.*<\/tr>\n?)+/g, (m) => '<table>' + m.replace(/\n/g, '') + '</table>');
      return h.replace(/\n/g, '<br>');
    }).join('');
  }
  function spark(svg, arr, color) {
    if (!arr || !arr.length) { svg.innerHTML = ''; return; }
    const max = Math.max(1, ...arr), n = arr.length, pts = arr.map((v, i) => [i * (300 / (n - 1 || 1)), 36 - (v / max) * 30]);
    const d = pts.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ');
    const last = pts[pts.length - 1];
    svg.innerHTML = `<path d="${d}" fill="none" stroke="${color}" stroke-width="1.4" opacity=".8" vector-effect="non-scaling-stroke"/>` +
      `<circle cx="${last[0]}" cy="${last[1]}" r="3" fill="${color}"/>`;
  }

  // ── clock ───────────────────────────────────────────────
  function tick() {
    const d = new Date(), p = (x) => String(x).padStart(2, '0');
    $('clk').innerHTML = `${p(d.getHours())}:${p(d.getMinutes())}<small>:${p(d.getSeconds())}</small>`;
    $('date').textContent = d.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' }).toUpperCase().replace(',', ' ·');
  }
  setInterval(tick, 1000); tick();

  // ── state machine for the orb ───────────────────────────
  function autoState() {
    const now = Date.now();
    if (now - S.error < 8000) return 'error';
    if (S.asks && S.asks.length) return 'listening';          // waiting on your answer
    const voiceLive = S.voice.mode !== 'off';
    if (voiceLive && S.bus.state !== 'idle') return S.bus.state === 'thinking' ? 'working' : S.bus.state;
    if (S.chat.status === 'busy') return now - S.lastDelta < 500 ? 'speaking' : 'working';
    if (S.chat.status === 'connecting') return 'working';
    return 'idle';
  }
  let lastUiState = '', lastUiManual = '';
  function refreshState() {
    const st = S.manual === 'auto' ? autoState() : S.manual;
    orb.setState(st);
    if (st === 'speaking' && S.voice.mode !== 'off' && S.bus.state === 'speaking') { orb.setLevel(S.bus.level); orb.setSamples(S.bus.samples); }
    else if (st === 'speaking') { orb.setLevel(0.35 + Math.random() * 0.2); orb.setSamples(null); }
    else orb.setLevel(0);
    if (st === lastUiState && S.manual === lastUiManual) return;
    lastUiState = st; lastUiManual = S.manual;
    $('sCore').textContent = st;
    document.querySelectorAll('#states button').forEach((b) => b.classList.toggle('live', b.dataset.s === st && S.manual === 'auto'));
    const cap = { idle: 'Ready · idle', listening: 'Listening…', working: 'Working…', speaking: 'Speaking', error: 'Something broke · see the transcript' }[st];
    if (!$('caption').dataset.pin) $('caption').textContent = cap;
  }
  setInterval(refreshState, 200);

  document.querySelectorAll('#states button').forEach((b) => b.addEventListener('click', () => {
    S.manual = b.dataset.s;
    document.querySelectorAll('#states button').forEach((x) => x.classList.toggle('on', x === b));
    refreshState();
  }));

  // ── channel & engine switch ─────────────────────────────
  function agyModelLabel() {
    const found = (S.agyModels || []).find((m) => m.id === S.agyModel);
    return (found && found.id) ? found.label : 'Gemini 4';
  }
  const NONE = { id: 'none', label: 'No agent', model: '', models: [] };
  const aname = () => S.aname || 'Claude';
  const custom = () => (S.engine === 'none' ? NONE : (S.custom || []).find((c) => c.id === S.engine));
  const engName = () => custom()?.label || (S.engine === 'antigravity' ? 'Antigravity' : 'Claude');
  function refreshCoreLabel() {
    const ch = S.channel;
    if (ch === 'voice') {
      const veng = (S.voice && S.voice.engine === 'antigravity') ? 'Antigravity' : 'Claude';
      $('coreTitle').textContent = 'VOICE';
      $('coreSub').textContent = `Voice line (${veng}) · hold ${S.ptt.toUpperCase()} to talk, or type here`;
    } else if (custom()) {
      $('coreTitle').textContent = custom().label.toUpperCase();
      $('coreSub').textContent = S.engine === 'none' ? 'Press + / − to add one' : `${custom().label} · ${custom().model || 'your engine'}`;
    } else if (S.engine === 'antigravity') {
      $('coreTitle').textContent = 'ANTIGRAVITY';
      $('coreSub').textContent = `Antigravity core · ${agyModelLabel()}`;
    } else {
      $('coreTitle').textContent = 'CLAUDE';
      $('coreSub').textContent = `${aname()} · Claude Code · ${modelLabel()}`;
    }
  }
  function refreshInputTarget() {
    const ch = S.channel;
    const isAgy = S.engine === 'antigravity';
    const veng = (S.voice && S.voice.engine === 'antigravity') ? 'Antigravity' : aname();
    const own = custom()?.label;
    $('input').placeholder = ch === 'chat'
      ? own ? `Write to ${own}…  (Enter to send)` : (isAgy ? 'Write to Antigravity…  (Enter to send)'  : `Write to ${aname()}…  (Enter to send)`)
      : `Write to ${veng} voice line (spoken reply)…`;
    $('dropzone').textContent = `Drop images to send to ${own || (isAgy ? 'Antigravity' : aname())}`;
  }
  function setChannel(ch) {
    S.channel = ch;
    document.querySelectorAll('#chanSwitch button').forEach((b) => b.classList.toggle('on', b.dataset.ch === ch));
    $('target').textContent = ch === 'chat' ? (S.engine === 'antigravity' ? 'AGY' : 'CHAT') : 'VOICE';
    $('target').classList.toggle('voice', ch === 'voice');
    refreshCoreLabel();
    refreshInputTarget();
  }
  // model picker: one dropdown, list + current value depend on the active engine
  function modelList() { if (custom()) { const dead = custom().broken || []; return (custom().models || []).filter((m) => !dead.includes(m)).map((m) => ({ id: m, label: m })); } return S.engine === 'antigravity' ? (S.agyModels || []) : (S.claudeModels || []); }
  function modelCur() { if (custom()) return custom().model || ''; return S.engine === 'antigravity' ? (S.agyModel || '') : (S.claudeModel || ''); }
  function modelLabel() {
    if (custom()) return custom().model || 'Model';
    const m = modelList().find((x) => x.id === modelCur());
    return m ? m.label : (S.engine === 'antigravity' ? 'Gemini 4' : 'Default (settings)');
  }
  function closeModelMenu() {
    $('modelMenu').hidden = true;
    $('modelBtn').setAttribute('aria-expanded', 'false');
  }
  function renderModels() {
    $('modelDD').hidden = !!custom() && !(custom().models || []).length;   // no list from a command-line agent
    $('modelName').textContent = modelLabel();
    $('modelDD').dataset.eng = S.engine;
    const cur = modelCur();
    $('modelMenu').innerHTML =
      `<div class="mdd-head">${esc(engName())} model</div>` +
      modelList().map((m) => `<button type="button" role="option" class="mdd-item${m.id === cur ? ' on' : ''}" data-id="${esc(m.id)}" aria-selected="${m.id === cur}">` +
        `<span>${esc(m.label)}</span><i class="mdd-check">✓</i></button>`).join('');
  }
  $('modelBtn').addEventListener('click', (ev) => {
    ev.stopPropagation();
    const open = $('modelMenu').hidden;
    $('modelMenu').hidden = !open;
    $('modelBtn').setAttribute('aria-expanded', String(open));
  });
  document.addEventListener('click', (ev) => { if (!$('modelDD').contains(ev.target)) closeModelMenu(); });
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') closeModelMenu(); });
  $('modelMenu').addEventListener('click', (ev) => {
    const it = ev.target.closest('.mdd-item');
    if (!it) return;
    const id = it.dataset.id;
    closeModelMenu();
    if (id === modelCur()) return;
    const own = custom();
    const body = own ? { engine: own.id, custom_model: id } : S.engine === 'antigravity' ? { engine: 'antigravity', model: id } : { engine: 'claude', claude_model: id };
    post(BASE + '/api/engine', body).then((r) => {
      if (r.error) { toast(r.error, 1); return; }
      if (own) own.model = id; else if (S.engine === 'antigravity') S.agyModel = r.agy_model || ''; else S.claudeModel = r.claude_model || '';
      renderModels(); refreshCoreLabel();
      toast(`Model: ${modelLabel()}`);
    });
  });
  function renderEngine(eng, model, models, cModel, cModels) {
    S.engine = [...(S.builtins || []), ...(S.custom || []).map((c) => c.id)].includes(eng) ? eng : 'none';
    if (model !== undefined) S.agyModel = model || '';
    if (Array.isArray(models) && models.length) S.agyModels = models;
    if (cModel !== undefined) S.claudeModel = cModel || '';
    if (Array.isArray(cModels) && cModels.length) S.claudeModels = cModels;
    document.querySelectorAll('#engSwitch button').forEach((b) => b.classList.toggle('on', b.dataset.eng === S.engine));
    const pick = document.querySelector('#engSwitch select');
    if (pick) pick.value = S.engine;
    const lab = $('useLab');
    if (lab) lab.textContent = custom() ? `${custom().label} · no usage gauge` : S.engine === 'antigravity' ? 'Gemini · weekly usage' : 'Claude · weekly usage';
    if (custom()) { $('useNum').textContent = '—'; $('useBar').style.width = '0'; $('use5').textContent = ''; }
    if (S.channel === 'chat') $('target').textContent = S.engine === 'antigravity' ? 'AGY' : 'CHAT';
    renderModels();
    refreshCoreLabel();
    refreshInputTarget();
  }
  document.querySelectorAll('#chanSwitch button').forEach((b) => b.addEventListener('click', () => setChannel(b.dataset.ch)));
  // ── add an agent by API key ──
  const BUILTIN = { claude: 'Claude', antigravity: 'Antigravity' };
  const PROVIDERS = [
    ['Claude Code (installed on this PC)', 'builtin:claude'],
    ['Antigravity CLI (installed on this PC)', 'builtin:antigravity'],
    ['OpenAI', 'https://api.openai.com/v1/chat/completions'],
    ['Anthropic', 'https://api.anthropic.com/v1/chat/completions'],
    ['Google Gemini', 'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions'],
    ['OpenRouter', 'https://openrouter.ai/api/v1/chat/completions'],
    ['NVIDIA NIM', 'https://integrate.api.nvidia.com/v1/chat/completions'],
    ['Ollama (this PC)', 'http://127.0.0.1:11434/v1/chat/completions'],
    ['LM Studio (this PC)', 'http://127.0.0.1:1234/v1/chat/completions'],
    ['Other', ''],
  ];
  const NIM_WARNING = 'Heads up: NVIDIA NIM engines often choke on screenshots and images: expect a 504 error and a disconnect while it tries to reconnect. Stick to text with NIM.';
  function warnFor() {
    const nim = $('engUrl').value.includes('api.nvidia.com');
    $('engWarn').textContent = nim ? NIM_WARNING : ''; $('engWarn').hidden = !nim;
  }
  $('engUrl').addEventListener('input', warnFor);
  $('engRemote').hidden = ['127.0.0.1', 'localhost', '[::1]'].includes(location.hostname);
  $('engProvider').innerHTML = PROVIDERS.map(([n], i) => `<option value="${i}">${n}</option>`).join('');
  let modelAsk = 0;
  function loadModels() {
    const ask = ++modelAsk;              // a slow earlier provider must not overwrite a newer answer
    $('engModels').innerHTML = '';
    if (!$('engUrl').value) return;
    post(BASE + '/api/engines', { action: 'models', url: $('engUrl').value.trim(), key: $('engKey').value })
      .then((r) => { if (ask === modelAsk) $('engModels').innerHTML = (r.models || []).map((m) => `<option value="${esc(m)}">`).join(''); });
  }
  let keyOrigin = '';
  const originOf = () => { try { return new URL($('engUrl').value.trim()).origin; } catch (e) { return ''; } };
  $('engKey').addEventListener('input', () => { keyOrigin = originOf(); });
  $('engUrl').addEventListener('change', () => { if ($('engKey').value && keyOrigin && originOf() !== keyOrigin) $('engKey').value = ''; loadModels(); });
  $('engKey').addEventListener('change', loadModels);
  function fillProvider() {
    const [name, url] = PROVIDERS[$('engProvider').value];
    const builtin = url.startsWith('builtin:');
    $('engApi').hidden = builtin;
    if (builtin) { $('engUrl').value = ''; return; }
    $('engKey').value = '';          // a key belongs to one provider: never carry it to the next
    $('engUrl').value = url;
    $('engLabel').value = url ? name.replace(' (this PC)', '') : '';
    warnFor();
    loadModels();
  }
  $('engProvider').addEventListener('change', fillProvider);
  $('engAdd').addEventListener('click', () => { $('engForm').reset(); engSay(''); fillProvider(); $('engDialog').showModal(); });
  $('engCancel').addEventListener('click', () => $('engDialog').close());
  // a toast draws underneath an open dialog, so the form reports its own errors
  function engSay(msg) { $('engMsg').textContent = msg || ''; $('engMsg').hidden = !msg; }
  function renderEngList() {
    $('engList').innerHTML = (S.builtins || []).map((id) => `<div class="eng-row"><span>${BUILTIN[id]}</span><button type="button" data-builtin="${id}">Remove</button></div>`).join('') + (S.custom || []).map((c) => `<div class="eng-row"><span>${esc(c.label)}</span>` + (c.removable
      ? `<button type="button" data-rm="${esc(c.id)}">Remove</button>`
      : '<small>in cchq.local.json: delete its entry and restart</small>') + '</div>').join('') || '';
    if (!$('engList').innerHTML) $('engList').innerHTML = '<p>None added yet.</p>';
  }
  $('engList').addEventListener('click', (ev) => {
    const id = ev.target.dataset.rm, builtin = ev.target.dataset.builtin;
    if (builtin) post(BASE + '/api/engines', { action: 'remove', builtin }).then((r) => engSay(r.error));
    if (id && confirm('Remove this agent and its saved key from this PC?')) post(BASE + '/api/engines', { action: 'remove', id }).then((r) => engSay(r.error));
  });
  $('engForm').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const picked = PROVIDERS[$('engProvider').value][1];
    const own = picked.startsWith('builtin:') ? { action: 'add', builtin: picked.slice(8) } : null;
    const btn = $('engForm').querySelector('[type=submit]');
    btn.disabled = true; btn.textContent = 'Adding…'; engSay('');
    post(BASE + '/api/engines', own || { action: 'add', label: $('engLabel').value, url: $('engUrl').value, model: $('engModel').value, key: $('engKey').value })
      .then((r) => {
        btn.disabled = false; btn.textContent = 'Add';
        if (r.error) return engSay(r.error);
        $('engKey').value = ''; $('engDialog').close(); toast('Added. Pick it at the top.');
      });
  });
  const narrow = matchMedia('(max-width:640px)');
  narrow.addEventListener('change', () => { if (S.custom) { addEngines(S.custom, S.builtins); renderEngine(S.engine); } });
  function addEngines(list, builtins) {
    S.custom = list || []; S.builtins = builtins || [];
    const all = [...S.builtins.map((id) => ({ id, label: BUILTIN[id] })), ...S.custom];
    $('engSwitch').innerHTML = narrow.matches || all.length > 3   // phones, or more than three agents: one dropdown
      ? `<select aria-label="Active agent">${all.map((c) => `<option value="${esc(c.id)}">${esc(c.label)}</option>`).join('')}</select>`
      : all.map((c) => `<button data-eng="${esc(c.id)}">${c.id === 'antigravity' ? '<i class="glyph">✦</i>' : ''}${esc(c.label)}</button>`).join('');
    if ($('engSwitch').querySelector('select')) $('engSwitch').querySelector('select').value = S.engine;
    $('engSwitch').hidden = !all.length;
    document.querySelectorAll('#vEngSwitch button').forEach((b) => { b.hidden = !S.builtins.includes(b.dataset.veng); });
    renderEngList();
  }
  $('engSwitch').addEventListener('change', (ev) => pickEngine(ev.target.value));
  $('engSwitch').addEventListener('click', (ev) => pickEngine(ev.target.closest('button')?.dataset.eng));
  function pickEngine(eng) {
    if (!eng || eng === S.engine) return;
    post(BASE + '/api/engine', { engine: eng }).then((r) => {
      if (r.error) toast(r.error, 1);
      else { renderEngine(eng, r.agy_model); setChannel('chat'); toast(`Engine: ${engName()}`); }
    });
  }

  // ── transcript ──────────────────────────────────────────
  let drawerOpen = false;
  function openDrawer(v) {
    drawerOpen = v === undefined ? !drawerOpen : v;
    $('drawer').classList.toggle('closed', !drawerOpen);
    document.body.classList.toggle('drawer-open', drawerOpen);
    if (drawerOpen) $('feed').scrollTop = $('feed').scrollHeight;
  }
  $('drawerBtn').addEventListener('click', () => openDrawer());

  const MAX_ENTRIES = 200;
  function pruneEntries() {
    while (S.entries.size > MAX_ENTRIES) {
      const oldestId = S.entries.keys().next().value;
      S.entries.delete(oldestId);
      const oldEl = document.getElementById('m-' + oldestId);
      if (oldEl) oldEl.remove();
    }
  }

  function renderEntry(e) {
    const feed = $('feed');
    const empty = feed.querySelector('.empty'); if (empty) empty.remove();
    let el = document.getElementById('m-' + e.id);
    const stick = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 60;
    if (!el) {
      el = document.createElement('div'); el.id = 'm-' + e.id;
      el.className = `msg ${e.who} ${e.ch}${e.engine === 'antigravity' ? ' agy' : ''}`;
      feed.appendChild(el);
    }
    if (e.ch === 'sys') el.textContent = e.text;
    else if (e.ch === 'tool') renderTool(el, e);
    else {
      const who = e.who === 'you' ? 'You' : esc(e.label || (e.engine === 'antigravity' ? 'Antigravity' : aname()));
      const t = new Date((e.ts || Date.now() / 1000) * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
      el.innerHTML = `<div class="meta"><span class="ch">${e.ch}</span> · ${who} · ${t}</div><div class="body">${md(e.text || '')}</div>`;
      if (e.imgs && e.imgs.length) {
        const box = document.createElement('div'); box.className = 'imgs';
        e.imgs.forEach((src) => { if (/^data:image\/jpeg;base64,[A-Za-z0-9+/=]+$/.test(src)) { const i = new Image(); i.src = src; box.appendChild(i); } });
        el.appendChild(box);
      }
    }
    pruneEntries();
    $('entryCount').textContent = S.entries.size;
    if (stick) feed.scrollTop = feed.scrollHeight;
    if (e.who === 'agent' && e.text) {
      const c = $('caption'); c.textContent = e.text.replace(/\s+/g, ' ').slice(0, 180); c.dataset.pin = '1';
      clearTimeout(c._t); c._t = setTimeout(() => delete c.dataset.pin, 9000);
    }
  }

  // ── activity rows: one per tool call, click to see the command / diff / output ──
  function renderTool(el, e) {
    const open = el.classList.contains('open');
    el.className = `msg act ${e.state || 'run'}${e.sub ? ' sub' : ''}${open ? ' open' : ''}`;
    const d = e.detail || {};
    let det = '';
    if (d.kind === 'diff') det = `<div class="olab">removed</div><pre class="del">${esc(d.old || '')}</pre><div class="olab">added</div><pre class="add">${esc(d.new || '')}</pre>`;
    else if (d.kind === 'code') det = `<pre>${esc(d.text || '')}</pre>`;
    if (e.out) det += `<div class="olab">${e.state === 'err' ? 'error' : 'output'}</div><pre>${esc(e.out)}</pre>`;
    el.innerHTML = `<div class="row"><i class="st"></i><span class="tn">${esc(e.name || 'tool')}</span><span class="ts">${esc(e.text || '')}</span>` +
      (det ? '<span class="car">▾</span>' : '') + `</div>` + (det ? `<div class="det">${det}</div>` : '');
    el.querySelector('.row').onclick = () => el.classList.toggle('open');
  }

  // ── questions from the agent (AskUserQuestion) rendered as buttons ──
  let askSig = '';
  function renderAsks(list) {
    S.asks = list || [];
    const sig = S.asks.map((a) => a.id).join(',');
    if (sig === askSig) return; askSig = sig;
    const box = $('askbox'); box.innerHTML = '';
    S.asks.forEach((a) => {
      const picks = {};                      // question text -> Set of labels
      const wrap = document.createElement('div');
      (a.questions || []).forEach((q) => {
        const qt = String(q.question || ''); picks[qt] = new Set();
        const div = document.createElement('div'); div.className = 'ask';
        div.innerHTML = `<h5>${esc(q.header || 'Question')}${q.multiSelect ? ' · pick any' : ''}</h5><div class="q">${esc(qt)}</div><div class="opts"></div>`;
        const opts = div.querySelector('.opts');
        (q.options || []).forEach((o) => {
          const b = document.createElement('button'); b.className = 'opt'; b.type = 'button';
          b.innerHTML = `${esc(String(o.label || ''))}${o.description ? `<small>${esc(String(o.description))}</small>` : ''}`;
          b.onclick = () => {
            const s = picks[qt], lab = String(o.label || '');
            if (q.multiSelect) { s.has(lab) ? s.delete(lab) : s.add(lab); }
            else { s.clear(); s.add(lab); opts.querySelectorAll('.opt').forEach((x) => x.classList.remove('sel')); }
            b.classList.toggle('sel', s.has(lab));
          };
          opts.appendChild(b);
        });
        const other = document.createElement('input'); other.className = 'other'; other.placeholder = 'Or type your own answer…';
        other.dataset.q = qt; div.appendChild(other);
        wrap.appendChild(div);
      });
      const act = document.createElement('div'); act.className = 'ask-actions';
      act.innerHTML = '<button type="button" class="ghost">Dismiss</button><button type="button" class="send">Answer</button>';
      act.children[0].onclick = () => post(BASE + '/api/ask', { id: a.id, dismiss: true });
      act.children[1].onclick = () => {
        const answers = {};
        (a.questions || []).forEach((q) => {
          const qt = String(q.question || ''), typed = wrap.querySelector(`input.other[data-q="${CSS.escape(qt)}"]`).value.trim();
          const sel = [...picks[qt]];
          if (q.multiSelect) { const v = typed ? sel.concat([typed]) : sel; if (v.length) answers[qt] = v; }
          else if (typed || sel.length) answers[qt] = typed || sel[0];
        });
        if (!Object.keys(answers).length) return toast('Pick an option or type an answer first.', 1);
        post(BASE + '/api/ask', { id: a.id, answers }).then((r) => r.ok ? null : toast(`Answer not taken: ${r.result || r.error}`, 1));
      };
      wrap.appendChild(act); box.appendChild(wrap);
    });
    if (S.asks.length) { openDrawer(true); toast(`${S.engine === 'antigravity' ? 'Antigravity' : aname()} is asking you something.`); }
  }

  // ── images: paste, drop, or the ＋ img button. Downscaled in the browser before sending ──
  const pending = [];                         // {media_type, data, thumb}
  function scaleTo(img, max, type, q) {
    const k = Math.min(1, max / Math.max(img.naturalWidth, img.naturalHeight));
    const c = document.createElement('canvas'); c.width = Math.round(img.naturalWidth * k); c.height = Math.round(img.naturalHeight * k);
    const x = c.getContext('2d'); x.fillStyle = '#fff'; if (type === 'image/jpeg') x.fillRect(0, 0, c.width, c.height);
    x.drawImage(img, 0, 0, c.width, c.height);
    return c.toDataURL(type, q);
  }
  function addImage(file) {
    if (custom()?.nim) toast(NIM_WARNING, 1);
    if (!file || !/^image\//.test(file.type)) return;
    if (pending.length >= 6) return toast('Six images max per message.', 1);
    const url = URL.createObjectURL(file), img = new Image();
    img.onload = () => {
      // PNG keeps screenshots crisp; switch to JPEG when the PNG would be heavy
      let full = scaleTo(img, 1568, 'image/png');
      let media = 'image/png';
      if (full.length > 3_500_000) { full = scaleTo(img, 1568, 'image/jpeg', 0.88); media = 'image/jpeg'; }
      pending.push({ media_type: media, data: full.split(',')[1], thumb: scaleTo(img, 240, 'image/jpeg', 0.7) });
      URL.revokeObjectURL(url); renderChips();
    };
    img.onerror = () => { URL.revokeObjectURL(url); toast('Could not read that image.', 1); };
    img.src = url;
  }
  function renderChips() {
    const box = $('chips'); box.innerHTML = '';
    pending.forEach((p, i) => {
      const c = document.createElement('div'); c.className = 'chip';
      const im = new Image(); im.src = p.thumb; c.appendChild(im);
      const x = document.createElement('b'); x.textContent = '×'; x.title = 'Remove'; x.onclick = () => { pending.splice(i, 1); renderChips(); };
      c.appendChild(x); box.appendChild(c);
    });
  }
  $('attachBtn').addEventListener('click', () => $('fileIn').click());
  $('fileIn').addEventListener('change', (e) => { [...e.target.files].forEach(addImage); e.target.value = ''; });
  document.addEventListener('paste', (e) => {
    const files = [...(e.clipboardData ? e.clipboardData.items : [])].filter((it) => it.kind === 'file').map((it) => it.getAsFile());
    if (files.length) { e.preventDefault(); files.forEach(addImage); $('input').focus(); }
  });
  let dragN = 0;
  document.addEventListener('dragenter', (e) => { if ([...e.dataTransfer.types].includes('Files')) { dragN++; document.body.classList.add('dragging'); } });
  document.addEventListener('dragleave', () => { if (--dragN <= 0) { dragN = 0; document.body.classList.remove('dragging'); } });
  document.addEventListener('dragover', (e) => e.preventDefault());
  document.addEventListener('drop', (e) => { e.preventDefault(); dragN = 0; document.body.classList.remove('dragging'); [...e.dataTransfer.files].forEach(addImage); });

  // ── vitals ──────────────────────────────────────────────
  const label = (n) => n.replace(/-/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
  function renderVitals(v) {
    $('statCard').hidden = !v.stat;
    if (v.stat) {
      $('statName').textContent = v.stat.label;
      $('statNum').textContent = v.stat.value || '—';
      $('statSub').textContent = `${v.sessions} session${v.sessions === 1 ? '' : 's'} today`;
    }
    const act = v.activity || [];
    $('actNum').textContent = act.length ? act[act.length - 1] : '—';
    $('actSub').textContent = `today · ${act.reduce((a, b) => a + b, 0)} in 14d`;
    spark($('spAct'), act, '#9d8cff');
    const pr = v.priorities || { top: [] };
    $('dirSub').textContent = `top.3 · ${pr.open} open` + (pr.hidden ? ` · ${pr.hidden} hidden` : '');
    $('directives').innerHTML = pr.top.length ? pr.top.map((d) => `<li><div><span>${esc(d.title)}</span><em>${esc(d.tag || '')}</em></div></li>`).join('')
      : '<li class="muted">Nothing open</li>';
    const sk = v.skills || { project: [], quick: [], other: 0 };
    const grid = $('skills'); grid.innerHTML = '';
    sk.project.forEach((s) => {
      const b = document.createElement('button'); b.className = 'skill'; b.title = s.desc;
      b.innerHTML = `<span>${esc(s.label || label(s.name))}</span><b>⟶</b>`;
      b.addEventListener('click', () => post(BASE + '/api/skill', { name: s.name }).then((r) => r.error ? toast(r.error, 1) : (toast(`Sent to chat: ${s.label || label(s.name)}`), setChannel('chat'))));
      grid.appendChild(b);
    });
    (sk.quick || []).forEach((q) => {
      const b = document.createElement('button'); b.className = 'skill q'; b.title = q.prompt;
      b.innerHTML = `<span>${esc(q.label)}</span><b>⟶</b>`;
      b.addEventListener('click', () => { post(BASE + '/api/chat', { text: q.prompt }); toast(`Sent to chat: ${q.label}`); });
      grid.appendChild(b);
    });
    $('skillCount').textContent = `${sk.project.length + sk.other} ↗`;
    $('skillList').innerHTML = sk.project.map((s) => `<div><b>${esc(s.name)}</b> · project</div>`).join('') +
      `<div>+ ${sk.other} built-in Claude skills (docs, pdf, xlsx, browser…)</div>`;
  }
  $('browseBtn').addEventListener('click', () => { const l = $('skillList'); l.hidden = !l.hidden; });

  function renderSys(m) {
    $('memNum').textContent = `${m.used_pct}%`;
    $('memSub').textContent = `${m.free_gb} of ${m.total_gb} GB free`;
    const bar = $('memBar'); bar.style.width = `${m.used_pct}%`; bar.classList.toggle('hot', m.used_pct >= 85);
  }
  function renderUsage(u) {
    const w = u.seven_day, f = u.five_hour;
    if (w && w.pct != null) {
      const p = Math.round(w.pct);
      $('useNum').textContent = p; $('useBar').style.width = p + '%'; $('useMark').style.left = `calc(${p}% - 1px)`;
    }
    if (f && f.pct != null) $('use5').textContent = `5-hour window: ${Math.round(f.pct)}% used`;
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({ type: 'mbl-usage', usage: u }, window.location.origin);
      }
    } catch {}
  }

  // ── voice panel ─────────────────────────────────────────
  function renderVoice(v) {
    S.voice = v; S.ptt = v.ptt || S.ptt;
    const veng = v.engine === 'antigravity' ? 'antigravity' : 'claude';
    document.querySelectorAll('#vEngSwitch button').forEach((b) => b.classList.toggle('on', b.dataset.veng === veng));
    const txt = { ours: v.stopping ? 'ending…' : v.ready ? 'live' : 'starting…', external: 'running (other window)', off: 'off' }[v.mode];
    $('vStatus').textContent = txt; $('sVoice').textContent = v.mode === 'off' ? 'off' : (v.stopping ? 'ending' : v.ready ? 'live' : v.mode === 'ours' ? 'starting' : 'external');
    $('vTalk').textContent = v.mic === 'open' ? 'hands-free listening' : `hold ${String(v.ptt).toUpperCase()}`;
    const btn = $('callBtn');
    btn.classList.toggle('live', v.mode !== 'off' && (v.ready || v.mode === 'external'));
    btn.classList.toggle('busy', v.mode === 'ours' && !v.ready);
    $('voiceHint').textContent = v.mode === 'off' ? 'start live call' : v.mode === 'external' ? 'running elsewhere' : 'end call';
    if (S.channel === 'voice') setChannel('voice');
    syncRenderActive();
  }
  document.querySelectorAll('#vEngSwitch button').forEach((b) => b.addEventListener('click', () => {
    const eng = b.dataset.veng;
    if (S.voice.engine === eng) return;
    post(BASE + '/api/voice/engine', { engine: eng }).then((r) => {
      if (r.error) toast(r.error, 1);
      else if (S.voice.mode === 'ours') toast(`Next voice call will use ${eng === 'antigravity' ? 'Antigravity' : 'Claude'} (end current call to switch).`);
      else toast(`Voice engine: ${eng === 'antigravity' ? 'Antigravity' : 'Claude'}`);
    });
  }));
  $('callBtn').addEventListener('click', () => {
    if (S.voice.mode === 'external') return toast('The voice line is running in another window. Hang up there (say goodbye to it) to run it from here.');
    const action = S.voice.mode === 'ours' ? 'stop' : 'start';
    post(BASE + '/api/voice/' + action).then((r) => {
      if (r.error || (r.result && r.result !== 'ok')) toast(`Voice: ${r.error || r.result}`, 1);
      else toast(action === 'start' ? 'Voice line starting: the greeting plays when the ears are warm.' : 'Hanging up the voice line…');
    });
  });
  const waveCv = $('wave');
  const wctx = waveCv.getContext('2d');
  let waveRaf = 0, waveLast = 0, hostVisible = true;
  function paintWave(animated) {
    const W = waveCv.width, H = waveCv.height; wctx.clearRect(0, 0, W, H);
    const s = animated && S.bus.samples && S.bus.samples.length ? S.bus.samples : null, n = 48;
    const now = animated ? Date.now() : 0;
    wctx.fillStyle = s ? 'rgba(95,242,208,.85)' : 'rgba(95,242,208,.22)';
    const step = W / n, barW = step - 2;
    for (let i = 0; i < n; i++) {
      const v = s ? Math.abs(s[Math.floor(i * s.length / n)]) : (animated ? 0.03 + 0.02 * Math.sin(now / 600 + i * 0.5) : 0.03);
      const h = Math.max(2, v * H * 1.6);
      wctx.fillRect(i * step + 1, (H - h) / 2, barW, h);
    }
  }
  function drawWave(now) {
    waveRaf = 0;
    if (!hostVisible || document.hidden || S.voice.mode === 'off') { paintWave(false); return; }
    waveRaf = requestAnimationFrame(drawWave);
    if (waveLast && now - waveLast < 32) return; // ~30fps when voice is live
    waveLast = now;
    paintWave(true);
  }
  function syncRenderActive() {
    const vis = hostVisible && !document.hidden;
    const stageCovered = !!(window.JOS && window.JOS.stageOwner);
    orb.setPaused(!vis || stageCovered);
    const wantWave = vis && S.voice.mode !== 'off';
    if (wantWave && !waveRaf) {
      waveLast = 0;
      waveRaf = requestAnimationFrame(drawWave);
    } else if (!wantWave) {
      if (waveRaf) { cancelAnimationFrame(waveRaf); waveRaf = 0; }
      paintWave(false);
    }
  }
  document.addEventListener('visibilitychange', syncRenderActive);
  window.addEventListener('message', (ev) => {
    if (ev.origin !== window.location.origin) return;
    if (ev.data && ev.data.type === 'mbl-core-visibility') {
      hostVisible = !!ev.data.visible;
      syncRenderActive();
    }
  });
  paintWave(false);

  // ── composer ────────────────────────────────────────────
  $('composer').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const text = $('input').value.trim(); if (!text && !pending.length) return;
    if (S.channel === 'voice') {
      if (pending.length) return toast('The voice line can\'t see images: switch to Chat to send them.', 1);
      if (S.voice.mode !== 'ours') return toast(S.voice.mode === 'external' ? 'The voice line runs in another window, so this page can\'t type into it.' : 'Start the voice line first (the ••• button under Voice).', 1);
      post(BASE + '/api/voice/say', { text }).then((r) => r.ok ? null : toast(`Voice: ${r.result || r.error}`, 1));
    } else {
      const body = { text };
      if (pending.length) {
        body.images = pending.map((p) => ({ media_type: p.media_type, data: p.data }));
        body.thumbs = pending.map((p) => p.thumb);
      }
      post(BASE + '/api/chat', body).then((r) => r.error ? toast(r.error, 1) : null);
      pending.length = 0; renderChips();
      openDrawer(true);
    }
    $('input').value = '';
  });
  $('stopBtn').addEventListener('click', () => post(BASE + '/api/chat/stop').then(() => toast('Stopped the chat reply.')));
  $('clearBtn').addEventListener('click', () => post(BASE + '/api/transcript/clear'));
  $('newBtn').addEventListener('click', () => { if (confirm('Start a fresh chat session? The current one ends (the vault keeps the memory).')) post(BASE + '/api/chat/reset'); });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') openDrawer(false);
    if (e.key === '/' && document.activeElement !== $('input')) { e.preventDefault(); $('input').focus(); }
  });

  // ── tool ticker ─────────────────────────────────────────
  function addTool(name, summary) {
    const ul = $('ticker'); const m = ul.querySelector('.muted'); if (m) m.remove();
    const li = document.createElement('li'); li.title = summary || '';
    li.innerHTML = `<b class="tk">${esc(name)}</b><em>${esc((summary || '').slice(0, 60))}</em><span>${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</span>`;
    ul.prepend(li); while (ul.children.length > 7) ul.lastChild.remove();
  }

  // ── add-on slot ─────────────────────────────────────────
  // Phones: vault data, skills and add-ons fold away. Wider screens keep them open.
  const phone = matchMedia('(max-width:820px)');
  const folds = document.querySelectorAll('details.fold');
  const setFolds = () => folds.forEach((d) => { d.open = !phone.matches; });
  folds.forEach((d) => d.querySelector('summary').addEventListener('click', (e) => { if (!phone.matches) e.preventDefault(); }));
  phone.addEventListener('change', setFolds);
  setFolds();

  // Each add-on lives in static/addons/<id>/ and is listed in static/addons/addons.json. It gets window.JOS:
  // a sidebar slot, an optional center-stage pane, and the live voice/chat state. Add-ons never touch the core.
  const hooks = {};
  const panes = {};
  const JOS = window.JOS = {
    on(k, f) { (hooks[k] = hooks[k] || []).push(f); },
    emit(k, d) { (hooks[k] || []).forEach((f) => { try { f(d); } catch (e) { console.error('[addon]', k, e); } }); },
    toast, esc, post,
    state: () => ({ voice: S.voice, bus: S.bus, chat: S.chat }),
    card(id) { const el = document.createElement('div'); el.className = 'acard'; el.dataset.addon = id; $('addons').appendChild(el); return el; },
    pane(id, title) {                         // a full-size pane over the core stage, hidden until shown
      if (panes[id]) return panes[id].body;
      const p = document.createElement('div'); p.className = 'apane'; p.dataset.addon = id;
      const bar = document.createElement('div'); bar.className = 'abar';
      const t = document.createElement('span'); t.textContent = title || id;
      const back = document.createElement('button'); back.type = 'button'; back.className = 'ghost'; back.textContent = '✕ Back to core';
      back.onclick = () => JOS.hideStage();
      bar.append(t, back);
      const body = document.createElement('div'); body.style.cssText = 'flex:1;display:flex;flex-direction:column;min-height:0';
      p.append(bar, body); $('addonStage').appendChild(p);
      panes[id] = { el: p, body };
      return body;
    },
    showStage(id) {
      Object.entries(panes).forEach(([k, v]) => v.el.classList.toggle('on', k === id));
      document.querySelector('main').classList.add('addon-on'); JOS.stageOwner = id; JOS.emit('stage', id); syncRenderActive();
    },
    hideStage() { document.querySelector('main').classList.remove('addon-on'); JOS.stageOwner = null; JOS.emit('stage', null); syncRenderActive(); },
    stageOwner: null,
  };
  fetch(BASE + '/static/addons/addons.json', { cache: 'no-store' }).then((r) => r.json()).then((list) => {
    const on = (list || []).filter((a) => a && a.enabled !== false && /^\/static\/addons\/[\w-]+\/[\w.-]+\.js$/.test(a.entry || ''));
    $('addonSub').textContent = `${on.length} loaded`;
    on.forEach((a) => {
      if (a.css && /^\/static\/addons\/[\w-]+\/[\w.-]+\.css$/.test(a.css)) {
        const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = BASE + a.css + '?v=' + Date.now(); document.head.appendChild(l);
      }
      const s = document.createElement('script'); s.src = BASE + a.entry + '?v=' + Date.now();
      s.onerror = () => toast(`Add-on "${a.name || a.id}" failed to load.`, 1);
      document.body.appendChild(s);
    });
  }).catch(() => { $('addonSub').textContent = 'none'; });

  // ── live events ─────────────────────────────────────────
  function connect() {
    const es = new EventSource(BASE + '/api/events?token=' + encodeURIComponent(TOKEN));
    const on = (k, f) => es.addEventListener(k, (ev) => { try { f(JSON.parse(ev.data)); } catch (e) { console.error(k, e); } });
    let streamEngine = 'claude';
    on('hello', (h) => { S.ptt = h.ptt || S.ptt; setChannel(S.channel); });
    const dirtyDeltas = new Set();
    let deltaTimer = 0;
    function flushDeltas() {
      if (deltaTimer) { clearTimeout(deltaTimer); deltaTimer = 0; }
      if (!dirtyDeltas.size) return;
      for (const id of dirtyDeltas) {
        const e = S.entries.get(id); if (!e) continue;
        renderEntry(e);
        const el = document.getElementById('m-' + id); if (el && e.ch === 'chat' && S.chat.status === 'busy') el.classList.add('streaming');
      }
      dirtyDeltas.clear();
    }
    on('entry', (e) => {
      flushDeltas();
      if (e.ch === 'sys' && e.text) {
        if (/Switched engine to Antigravity|New Antigravity session/i.test(e.text)) streamEngine = 'antigravity';
        else if (/Switched engine to Claude|New chat session/i.test(e.text)) streamEngine = 'claude';
      } else if (!e.engine && e.who && e.who !== 'you' && e.who !== 'sys' && e.who !== 'tool') {
        e.engine = (e.ch === 'voice') ? ((S.voice && S.voice.engine) || 'claude') : streamEngine;
      }
      S.entries.set(e.id, e); renderEntry(e);
    });
    on('clear', () => {
      flushDeltas(); S.entries.clear();
      $('feed').innerHTML = '<div class="empty">The conversation lands here: chat and voice, one feed.</div>';
    });
    on('delta', (d) => {
      const e = S.entries.get(d.id); if (!e) return;
      e.text += d.text; S.lastDelta = Date.now();
      dirtyDeltas.add(d.id);
      if (!deltaTimer) deltaTimer = setTimeout(flushDeltas, 60);
    });
    on('engine', (e) => {
      if (e && e.active) {
        streamEngine = e.active;
        S.aname = e.assistant;
        addEngines(e.custom, e.builtins);
        renderEngine(e.active, e.agy_model, e.agy_models, e.claude_model, e.claude_models);
      }
    });
    on('chat', (c) => {
      S.chat = c; $('sChat').textContent = c.status;
      if (c.status !== 'busy') {
        flushDeltas();
        document.querySelectorAll('.msg.streaming').forEach((x) => x.classList.remove('streaming'));
      }
      if (c.status === 'error') { S.error = Date.now(); toast('Chat: ' + (c.detail || 'error'), 1); }
    });
    on('voice', (v) => { renderVoice(v); JOS.emit('voice', v); });
    on('bus', (b) => { S.bus = b; JOS.emit('bus', b); });
    on('vitals', renderVitals);
    on('sys', renderSys);
    on('usage', renderUsage);
    on('tool', (t) => { addTool(t.name, t.summary); S.lastTool = Date.now(); orb.burst(6); });
    on('patch', (p) => { const e = S.entries.get(p.id); if (!e) return; Object.assign(e, p); renderEntry(e); });
    on('asks', renderAsks);
    on('notice', (n) => { if (n.kind === 'error') S.error = Date.now(); toast(n.text, n.kind === 'error'); });
    // the server makes a new token every launch: if it restarted, this page's token is dead, so reload once it's back
    es.onerror = () => {
      $('sCore').textContent = 'reconnecting';
      es.close();
      const retry = () => fetch(BASE + '/api/ping', { cache: 'no-store' }).then((r) => r.ok ? location.reload() : setTimeout(retry, 2000))
        .catch(() => setTimeout(retry, 2000));
      setTimeout(retry, 1500);
    };
  }
  connect();
  setChannel('chat');
})();
