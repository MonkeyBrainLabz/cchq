/* CCHQ <-> YouTube Music bridge. Runs inside music.youtube.com ONLY when it is framed by the dashboard.
   Takes commands from the dashboard page (postMessage, origin-checked) and reports what's playing.
   In a normal top-level YT Music tab it does nothing. */
(function () {
  if (window.top === window) return;                                  // not framed: stay out of the way
  const PARENTS = ['http://127.0.0.1:8765', 'http://localhost:8765', 'http://127.0.0.1:8795', 'http://localhost:8795']; // 8765 = command center (/core/), 8795 = engine direct
  const anc = (location.ancestorOrigins && location.ancestorOrigins[0]) || '';
  if (!PARENTS.includes(anc)) return;                                  // framed by something else: do nothing

  const player = () => document.getElementById('movie_player');
  const video = () => document.querySelector('video');
  const click = (sel) => { const b = document.querySelector(sel); if (b) { b.click(); return true; } return false; };
  let userVol = null;                                                  // volume to restore after ducking

  function vol(v) {
    const p = player();
    if (p && p.setVolume) p.setVolume(Math.max(0, Math.min(100, Math.round(v))));
    else if (video()) video().volume = Math.max(0, Math.min(1, v / 100));
  }
  function getVol() {
    const p = player();
    if (p && p.getVolume) return p.getVolume();
    return video() ? Math.round(video().volume * 100) : 100;
  }

  const CMDS = {
    play() { const p = player(); if (p && p.playVideo) p.playVideo(); else if (video()) video().play(); },
    pause() { const p = player(); if (p && p.pauseVideo) p.pauseVideo(); else if (video()) video().pause(); },
    toggle() { const v = video(); if (v && v.paused) CMDS.play(); else CMDS.pause(); },
    next() { const p = player(); if (p && p.nextVideo) p.nextVideo(); else click('ytmusic-player-bar .next-button'); },
    prev() { const p = player(); if (p && p.previousVideo) p.previousVideo(); else click('ytmusic-player-bar .previous-button'); },
    volume(m) { userVol = null; vol(Number(m.value)); },
    duck(m) {
      if (m.on) { if (userVol === null) { userVol = getVol(); vol(userVol * (Number(m.factor) || 0.2)); } }
      else if (userVol !== null) { vol(userVol); userVol = null; }
    },
  };

  window.addEventListener('message', (ev) => {
    if (ev.source !== window.parent || !PARENTS.includes(ev.origin)) return;
    const m = ev.data;
    if (!m || m.jos !== 'ytm' || !Object.prototype.hasOwnProperty.call(CMDS, m.cmd)) return;
    try { CMDS[m.cmd](m); } catch (e) { console.warn('[cchq bridge]', e); }
  });

  // report "now playing" to the dashboard once a second
  setInterval(() => {
    const md = navigator.mediaSession && navigator.mediaSession.metadata;
    const v = video();
    const art = md && md.artwork && md.artwork.length ? md.artwork[md.artwork.length - 1].src : '';
    try {
      window.parent.postMessage({
        jos: 'ytm-status', bridge: true,
        title: md ? md.title : '', artist: md ? md.artist : '', art,
        playing: !!(v && !v.paused && !v.ended), volume: userVol === null ? getVol() : userVol, ducked: userVol !== null,
      }, anc);
    } catch (e) { /* parent gone */ }
  }, 1000);
})();
