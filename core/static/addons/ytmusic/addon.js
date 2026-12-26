/* YT Music add-on for CCHQ.
   - The real music.youtube.com in a center-stage pane (the "CCHQ frame bridge" extension in the dashboard's
     Chrome profile removes YT Music's X-Frame-Options so it can be framed, and runs the in-player bridge).
   - Sidebar card: now playing + prev / play-pause / next / open.
   - Auto-duck: drops the music to 20% while the voice line is listening, thinking or speaking.
   - Agent control: tools/ytm.py writes cmd.json next to this file; this page polls it and runs new commands. */
(function () {
  const J = window.JOS; if (!J) return;
  const ORIGIN = 'https://music.youtube.com';
  const CMD_URL = (window.JOS_BASE || '') + '/static/addons/ytmusic/cmd.json';
  const DUCK = 0.2;

  // Phone browsers run no extensions, so YT Music can't be framed there: hand off to the real app instead.
  const PHONE = /Android|iPhone|iPad|iPod/.test(navigator.userAgent);
  let phoneUrl = ORIGIN + '/';
  let frame = null, bridgeSeen = 0, loadedAt = 0, lastCmd = null, ducked = false, duckT = null;

  // ── sidebar card ──
  const card = J.card('ytmusic'); card.classList.add('ytm-card');
  const top = document.createElement('div'); top.className = 'ytm-top';
  const art = document.createElement('div'); art.className = 'ytm-art';
  const meta = document.createElement('div'); meta.className = 'ytm-meta';
  const lab = document.createElement('div'); lab.className = 'lab';
  const dot = document.createElement('i'); dot.className = 'dot';
  const st = document.createElement('span'); st.className = 'r'; st.textContent = 'off';
  lab.append(dot, document.createTextNode('YT Music'), st);
  const title = document.createElement('div'); title.className = 'ytm-title'; title.textContent = 'Not loaded';
  const artist = document.createElement('div'); artist.className = 'ytm-artist'; artist.textContent = 'Open it, or ask your agent to play something';
  meta.append(lab, title, artist); top.append(art, meta);
  const ctl = document.createElement('div'); ctl.className = 'ytm-ctl';
  [['prev', '⏮', 'Previous'], ['toggle', '⏯', 'Play / pause'], ['next', '⏭', 'Next']].forEach(([c, g, t]) => {
    const b = document.createElement('button'); b.type = 'button'; b.textContent = g; b.title = t;
    b.onclick = () => (frame ? send(c) : open()); ctl.appendChild(b);
  });
  const openBtn = document.createElement('button'); openBtn.type = 'button'; openBtn.className = 'ytm-open'; openBtn.textContent = 'Open ▸';
  openBtn.onclick = () => (J.stageOwner === 'ytmusic' ? J.hideStage() : open());
  ctl.appendChild(openBtn);
  const warn = document.createElement('div'); warn.className = 'ytm-warn';
  card.append(top, ctl, warn);
  if (PHONE) {
    ctl.querySelectorAll('button:not(.ytm-open)').forEach((b) => b.remove());   // no remote control of another app
    openBtn.textContent = 'Open app ▸';
    openBtn.onclick = () => window.open(phoneUrl, '_blank', 'noopener');
    artist.textContent = 'Plays in the YT Music app on your phone';
    title.textContent = 'YT Music';
    st.textContent = '';
  }
  J.on('stage', (id) => { if (!PHONE) openBtn.textContent = id === 'ytmusic' ? '◂ Core' : 'Open ▸'; });

  // ── the player pane ──
  const body = J.pane('ytmusic', 'YT Music · music.youtube.com');
  function ensureFrame(url) {
    if (frame) { if (url) { frame.src = url; loadedAt = Date.now(); } return; }
    frame = document.createElement('iframe');
    frame.allow = 'autoplay; encrypted-media; fullscreen; picture-in-picture; clipboard-write';
    frame.src = url || ORIGIN + '/';
    body.appendChild(frame);
    loadedAt = Date.now(); st.textContent = 'loading';
  }
  function open(url) { ensureFrame(url); J.showStage('ytmusic'); }
  function send(cmd, extra) {
    if (!frame || !frame.contentWindow) return false;
    frame.contentWindow.postMessage(Object.assign({ jos: 'ytm', cmd }, extra || {}), ORIGIN);
    return true;
  }

  // the extension's bridge reports what's playing about once a second
  window.addEventListener('message', (ev) => {
    if (!frame || ev.source !== frame.contentWindow || ev.origin !== ORIGIN) return;
    const m = ev.data; if (!m || m.jos !== 'ytm-status') return;
    bridgeSeen = Date.now(); warn.textContent = '';
    title.textContent = m.title || 'Nothing playing';
    artist.textContent = m.artist || (m.title ? '' : 'Pick something, or ask your agent to play something');
    art.style.backgroundImage = m.art && /^https:\/\//.test(m.art) ? `url("${m.art.replace(/"/g, '')}")` : '';
    st.textContent = m.ducked ? 'ducked' : (m.playing ? 'playing' : 'paused');
    card.classList.toggle('playing', !!m.playing);
  });
  // no bridge after the frame loads = the extension isn't installed (blank pane) or YT Music blocked the frame
  setInterval(() => {
    if (!frame || !loadedAt || Date.now() - loadedAt < 12000) return;
    if (Date.now() - bridgeSeen > 12000) {
      st.textContent = 'no bridge';
      warn.textContent = 'Not hearing from the player. If the pane is blank, the "CCHQ frame bridge" extension is not loaded in this browser profile (see core/README.md, YT Music add-on).';
    }
  }, 3000);

  // ── auto-duck under the voice line ──
  function evalDuck() {
    const s = J.state();
    const want = s.voice.mode !== 'off' && s.bus.state && s.bus.state !== 'idle';
    if (want === ducked) { clearTimeout(duckT); duckT = null; return; }
    if (want) { clearTimeout(duckT); duckT = null; ducked = true; send('duck', { on: true, factor: DUCK }); }
    else if (!duckT) duckT = setTimeout(() => { duckT = null; ducked = false; send('duck', { on: false }); }, 1200);
  }
  J.on('bus', evalDuck); J.on('voice', evalDuck);

  // ── commands from the agent (tools/ytm.py → cmd.json) ──
  function run(c) {
    if (PHONE) {   // the PC plays it; here we only remember the link so Open goes to the same thing
      if (c.cmd === 'load' && typeof c.url === 'string' && c.url.startsWith(ORIGIN + '/')) {
        phoneUrl = c.url; if (c.label) artist.textContent = c.label;
      }
      return;
    }
    // the agent started something: ask the command center to bring the Live Core into view so you catch it
    if (['load', 'open', 'play', 'next', 'prev'].includes(c.cmd) && window.parent !== window) {
      window.parent.postMessage({ type: 'cchq-show' }, window.location.origin);
    }
    switch (c.cmd) {
      case 'load':
        if (typeof c.url !== 'string' || !c.url.startsWith(ORIGIN + '/')) return;
        if (c.show || !frame) open(c.url); else ensureFrame(c.url);
        if (c.label) J.toast('YT Music: ' + c.label);
        break;
      case 'open': open(); break;
      case 'close': J.hideStage(); break;
      case 'play': case 'pause': case 'toggle': case 'next': case 'prev':
        if (!frame) { open(); J.toast('YT Music was not open yet: opened it. Say it again once it loads.'); } else send(c.cmd);
        break;
      case 'volume': send('volume', { value: Math.max(0, Math.min(100, Number(c.value) || 0)) }); break;
    }
  }
  function poll() {
    fetch(CMD_URL + '?t=' + Date.now(), { cache: 'no-store' })
      .then((r) => (r.ok ? r.json() : null))
      .then((c) => {
        if (!c || !c.id || c.id === lastCmd) return;
        const fresh = Date.now() / 1000 - Number(c.ts || 0) < 20;
        lastCmd = c.id;
        if (fresh) run(c);
      })
      .catch(() => {})
      .finally(() => setTimeout(poll, 700));
  }
  poll();
})();
