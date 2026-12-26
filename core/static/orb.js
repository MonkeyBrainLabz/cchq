/* CCHQ orb: a volumetric particle network that reacts to the agent's state.
   States: idle | listening | working | speaking | error.  Plain canvas 2D, no libraries. */
(function () {
  const TAU = Math.PI * 2;
  const PALETTE = {
    idle:      [95, 242, 208],
    listening: [255, 190, 92],
    working:   [130, 225, 255],
    speaking:  [95, 242, 208],
    error:     [255, 90, 106],
  };
  const SPIN = { idle: 0.10, listening: 0.05, working: 0.55, speaking: 0.22, error: 0.03 };
  const PULSE_RATE = { idle: 1.2, listening: 3, working: 16, speaking: 7, error: 0.5 };

  class Orb {
    constructor(canvas) {
      this.cv = canvas;
      this.ctx = canvas.getContext('2d');
      this.state = 'idle';
      this.level = 0;          // 0..1 voice loudness
      this.samples = null;     // 64 floats -1..1
      this.color = PALETTE.idle.slice();
      this.yaw = 0; this.spin = SPIN.idle; this.t = 0; this.scale = 1;
      this.pulses = []; this.pulseAcc = 0; this.flash = 0;
      this.last = performance.now();
      this._lastDraw = 0;
      this._raf = 0;
      this.paused = false;
      this._docHidden = !!document.hidden;
      this._build(750);
      this._resize();
      window.addEventListener('resize', () => this._resize());
      document.addEventListener('visibilitychange', () => {
        this._docHidden = !!document.hidden;
        this._syncLoop();
      });
      this._syncLoop();
    }

    _build(n) {
      const P = [];
      for (let i = 0; i < n; i++) {
        const u = Math.random(), v = Math.random();
        const th = TAU * u, ph = Math.acos(2 * v - 1);
        // denser toward the core, with a loose shell of stragglers
        const r = i < n * 0.88 ? Math.pow(Math.random(), 0.62) : 0.92 + Math.random() * 0.22;
        P.push({ x: r * Math.sin(ph) * Math.cos(th), y: r * Math.cos(ph), z: r * Math.sin(ph) * Math.sin(th),
                 th, r, seed: Math.random() * 1000, size: 0.5 + Math.random() * 1.4 });
      }
      // 2-3 nearest neighbours per point, deduplicated
      const E = new Set(), edges = [];
      for (let i = 0; i < n; i++) {
        const best = [];
        for (let j = 0; j < n; j++) {
          if (i === j) continue;
          const dx = P[i].x - P[j].x, dy = P[i].y - P[j].y, dz = P[i].z - P[j].z;
          const d = dx * dx + dy * dy + dz * dz;
          if (best.length < 3) { best.push([d, j]); best.sort((a, b) => a[0] - b[0]); }
          else if (d < best[2][0]) { best[2] = [d, j]; best.sort((a, b) => a[0] - b[0]); }
        }
        const k = 2 + (Math.random() < 0.5 ? 1 : 0);
        for (let m = 0; m < k; m++) {
          const j = best[m][1], key = i < j ? i * 10000 + j : j * 10000 + i;
          if (!E.has(key) && best[m][0] < 0.055) { E.add(key); edges.push([i, j]); }
        }
      }
      this.P = P; this.E = edges;
      this.sx = new Float32Array(n); this.sy = new Float32Array(n); this.sz = new Float32Array(n);
      this._edgeBuckets = [[], [], []];
      this._ptBuckets = [[], [], [], []];
    }

    _resize() {
      const dpr = Math.min(window.devicePixelRatio || 1, 1.25);
      const w = this.cv.clientWidth, h = this.cv.clientHeight;
      this.cv.width = Math.max(1, Math.round(w * dpr)); this.cv.height = Math.max(1, Math.round(h * dpr));
      this.dpr = dpr;
    }

    setPaused(p) {
      const next = !!p;
      if (next === this.paused) return;
      this.paused = next;
      this._syncLoop();
    }

    _syncLoop() {
      const run = !this.paused && !this._docHidden;
      if (run && !this._raf) {
        this.last = performance.now();
        this._lastDraw = 0;
        this._raf = requestAnimationFrame((n) => this._frame(n));
      } else if (!run && this._raf) {
        cancelAnimationFrame(this._raf);
        this._raf = 0;
      }
    }

    setState(s) { if (PALETTE[s] && s !== this.state) { this.state = s; if (s === 'working') this.burst(10); } }
    setLevel(l) { this.level = Math.max(0, Math.min(1, l || 0)); }
    setSamples(a) { this.samples = a && a.length ? a : null; }
    burst(n) { for (let i = 0; i < n; i++) this._spawnPulse(); this.flash = 1; }

    _spawnPulse() {
      if (!this.E.length) return;
      const e = this.E[(Math.random() * this.E.length) | 0];
      const rev = Math.random() < 0.5;
      this.pulses.push({ a: rev ? e[1] : e[0], b: rev ? e[0] : e[1], t: 0, dur: 0.35 + Math.random() * 0.6 });
    }

    _frame(now) {
      this._raf = 0;
      if (this.paused || this._docHidden) return;
      this._raf = requestAnimationFrame((n) => this._frame(n));
      const minInterval = this.state === 'idle' ? 32 : 16; // ~30fps idle, ~60fps active
      if (this._lastDraw && now - this._lastDraw < minInterval) return;
      this._lastDraw = now;

      let dt = (now - this.last) / 1000; this.last = now;
      if (dt > 0.1) dt = 0.1;
      this.t += dt;
      const S = this.state, ctx = this.ctx, W = this.cv.width, H = this.cv.height;
      // ease colour, spin and scale toward the state's targets
      const target = PALETTE[S];
      for (let k = 0; k < 3; k++) this.color[k] += (target[k] - this.color[k]) * Math.min(1, dt * 3);
      this.spin += (SPIN[S] - this.spin) * Math.min(1, dt * 2);
      this.yaw += this.spin * dt;
      let sc = 1 + Math.sin(this.t * 0.9) * 0.012;
      if (S === 'listening') sc = 0.9 + Math.sin(this.t * 2.2) * 0.02;
      if (S === 'speaking') sc = 1 + this.level * 0.10;
      if (S === 'working') sc = 1.02 + Math.sin(this.t * 6) * 0.008;
      this.scale += (sc - this.scale) * Math.min(1, dt * 6);
      this.flash = Math.max(0, this.flash - dt * 2);

      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, W, H);
      const cx = W / 2, cy = H * 0.44, R = Math.min(W, H) * 0.34 * this.scale;
      const cr = this.color[0] | 0, cg = this.color[1] | 0, cb = this.color[2] | 0;
      ctx.globalCompositeOperation = 'lighter';

      // core glow
      const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, R * 1.25);
      const ga = 0.30 + this.level * 0.25 + this.flash * 0.15 + (S === 'working' ? 0.08 : 0);
      g.addColorStop(0, `rgba(${Math.min(255, cr + 60)},${Math.min(255, cg + 13)},${Math.min(255, cb + 30)},${ga})`);
      g.addColorStop(0.3, `rgba(${cr},${cg},${cb},${ga * 0.45})`);
      g.addColorStop(0.65, `rgba(${cr},${cg},${cb},${ga * 0.12})`);
      g.addColorStop(1, 'rgba(0,0,0,0)');
      ctx.fillStyle = g; ctx.fillRect(cx - R * 1.3, cy - R * 1.3, R * 2.6, R * 2.6);

      // project points
      const cy_ = Math.cos(this.yaw), sy_ = Math.sin(this.yaw), tilt = 0.32, ct = Math.cos(tilt), st = Math.sin(tilt);
      const P = this.P, n = P.length, samp = this.samples;
      for (let i = 0; i < n; i++) {
        const p = P[i];
        let k = 1;
        if (S === 'speaking') {
          const bin = samp ? Math.abs(samp[Math.floor(((p.th / TAU) * 64)) % 64] || 0) : 0;
          k = 1 + (bin * 0.55 + this.level * 0.12) * p.r;
        } else if (S === 'working') {
          k = 1 + Math.sin(this.t * 7 + p.seed) * 0.025;
        } else if (S === 'error') {
          k = 1 + (Math.random() - 0.5) * 0.02;
        } else {
          k = 1 + Math.sin(this.t * 0.8 + p.seed) * 0.018;
        }
        const x = p.x * k, y = p.y * k, z = p.z * k;
        const x1 = x * cy_ + z * sy_, z1 = -x * sy_ + z * cy_;
        const y2 = y * ct - z1 * st, z2 = y * st + z1 * ct;
        const persp = 1 / (1.9 - z2 * 0.55);
        this.sx[i] = cx + x1 * R * persp * 1.6;
        this.sy[i] = cy + y2 * R * persp * 1.6;
        this.sz[i] = z2;
      }

      // edges in three depth buckets (reused arrays, minimal state changes)
      const E = this.E, buckets = this._edgeBuckets;
      buckets[0].length = 0; buckets[1].length = 0; buckets[2].length = 0;
      for (let e = 0; e < E.length; e++) {
        const edge = E[e];
        const d = (this.sz[edge[0]] + this.sz[edge[1]]) * 0.5;
        buckets[d < -0.25 ? 0 : d < 0.35 ? 1 : 2].push(edge);
      }
      const alphas = [0.07, 0.16, 0.30];
      ctx.lineWidth = 1 * this.dpr;
      for (let b = 0; b < 3; b++) {
        const list = buckets[b];
        if (!list.length) continue;
        ctx.strokeStyle = `rgba(${cr},${cg},${cb},${alphas[b] + this.flash * 0.1})`;
        ctx.beginPath();
        for (let k = 0; k < list.length; k++) {
          const i = list[k][0], j = list[k][1];
          ctx.moveTo(this.sx[i], this.sy[i]); ctx.lineTo(this.sx[j], this.sy[j]);
        }
        ctx.stroke();
      }

      // points batched into 4 alpha buckets (4 fill calls instead of 1,300)
      const pb = this._ptBuckets;
      pb[0].length = 0; pb[1].length = 0; pb[2].length = 0; pb[3].length = 0;
      for (let i = 0; i < n; i++) {
        const a = 0.22 + (this.sz[i] + 1) * 0.32 + (1 - P[i].r) * 0.25;
        const bi = a < 0.42 ? 0 : a < 0.62 ? 1 : a < 0.82 ? 2 : 3;
        pb[bi].push(i);
      }
      const pAlphas = [0.32, 0.52, 0.72, 0.92];
      const pr = Math.min(255, cr + 40), pg = Math.min(255, cg + 20), pbl = Math.min(255, cb + 20);
      for (let b = 0; b < 4; b++) {
        const list = pb[b];
        if (!list.length) continue;
        ctx.fillStyle = `rgba(${pr},${pg},${pbl},${pAlphas[b]})`;
        ctx.beginPath();
        for (let k = 0; k < list.length; k++) {
          const i = list[k];
          const s = P[i].size * (0.7 + (this.sz[i] + 1) * 0.45) * this.dpr;
          const x = this.sx[i], y = this.sy[i];
          ctx.moveTo(x + s, y);
          ctx.arc(x, y, s, 0, TAU);
        }
        ctx.fill();
      }

      // travelling thought pulses
      this.pulseAcc += dt * PULSE_RATE[S] * (S === 'speaking' ? 0.5 + this.level * 2 : 1);
      while (this.pulseAcc > 1) { this._spawnPulse(); this.pulseAcc -= 1; }
      const keep = [];
      for (const p of this.pulses) {
        p.t += dt / p.dur;
        if (p.t >= 1) continue;
        keep.push(p);
        const x = this.sx[p.a] + (this.sx[p.b] - this.sx[p.a]) * p.t;
        const y = this.sy[p.a] + (this.sy[p.b] - this.sy[p.a]) * p.t;
        const hot = S === 'speaking' && Math.random() < 0.15 ? [255, 160, 110] : [235, 255, 250];
        ctx.fillStyle = `rgba(${hot[0]},${hot[1]},${hot[2]},${0.85 * Math.sin(Math.PI * p.t)})`;
        ctx.beginPath(); ctx.arc(x, y, 2.2 * this.dpr, 0, TAU); ctx.fill();
        ctx.fillStyle = `rgba(${cr},${cg},${cb},${0.18 * Math.sin(Math.PI * p.t)})`;
        ctx.beginPath(); ctx.arc(x, y, 7 * this.dpr, 0, TAU); ctx.fill();
      }
      this.pulses = keep.slice(-80);
      ctx.globalCompositeOperation = 'source-over';
    }
  }
  window.Orb = Orb;
})();
