// Remote screen: H.264 from the tablet (through Citadel) decoded with WebCodecs onto a canvas;
// with control on, touches, the wheel and the keyboard go back. Packets: kind (0 meta JSON,
// 1 codec config SPS/PPS, 2 frame), flags (1 key frame), time in µs (8 bytes), data (Annex B).
(() => {
  const root = document.getElementById('screen');
  if (!root) return;
  const $ = s => root.querySelector(s);
  const canvas = $('.scr-canvas'), ctx = canvas.getContext('2d', { alpha: false });
  const stage = $('.scr-stage'), overlay = $('[data-overlay]'), msg = $('[data-msg]');
  const stateEl = $('[data-state]'), dot = $('[data-dot]'), stats = $('[data-stats]');
  const sw = $('[data-control-switch]'), help = $('[data-control-help]'), reconnect = $('[data-reconnect]');
  const keys = [...root.querySelectorAll('[data-key]')];
  const d = root.dataset;

  let ws = null, decoder = null, config = null, waitKey = true, control = false, live = false;
  // decoding: software first (hardware decoders may hold frames back without a word), the
  // other way if nothing shows; what went wrong, for the message
  let accel = [], accelIdx = 0, lastError = '', packets = 0, linkedAt = 0, watchdog = null;
  let frames = 0, bytes = 0, quality = localStorage.getItem('lvs-screen-q') || 'mid';

  const show = (text, { spin = true, retry = false } = {}) => {
    overlay.hidden = false;
    msg.textContent = text;
    overlay.classList.toggle('spin', spin);
    reconnect.hidden = !retry;
  };
  const status = (text, kind) => {
    stateEl.textContent = text;
    dot.className = 'dot' + (kind ? ' ' + kind : '');
  };
  const send = m => { if (ws && ws.readyState === 1) ws.send(JSON.stringify(m)); };

  // ---- decoding ----
  const hex = b => b.toString(16).padStart(2, '0');
  function codecOf(cfg) {               // avc1.PPCCLL from the SPS (NAL type 7)
    for (let i = 0; i + 6 < cfg.length; i++) {
      if (cfg[i] === 0 && cfg[i + 1] === 0 && cfg[i + 2] === 1 && (cfg[i + 3] & 0x1f) === 7) {
        return 'avc1.' + hex(cfg[i + 4]) + hex(cfg[i + 5]) + hex(cfg[i + 6]);
      }
    }
    return 'avc1.42e01f';
  }
  // Android's hardware encoders mark their H.264 "Baseline" while producing Constrained
  // Baseline (no FMO, ASO or redundant slices). VA-API decoders (Firefox on Intel and AMD)
  // know only the latter and refuse the stream: set constraint_set1 in the SPS. LVS Logs
  // 1.4.1 does it already; this is for older ones.
  function constrained(cfg) {
    for (let i = 0; i + 5 < cfg.length; i++) {
      if (cfg[i] === 0 && cfg[i + 1] === 0 && cfg[i + 2] === 1 && (cfg[i + 3] & 0x1f) === 7) {
        if (cfg[i + 4] === 66) cfg[i + 5] |= 0x40;
        break;
      }
    }
    return cfg;
  }
  async function chooseAccel() {
    accel = [];
    for (const h of ['prefer-software', 'no-preference', 'prefer-hardware']) {
      try {
        if ((await VideoDecoder.isConfigSupported({ codec: codecOf(config), hardwareAcceleration: h })).supported) accel.push(h);
      } catch (e) { /* not this one */ }
    }
    accelIdx = 0;
  }
  function configure() {
    if (decoder && decoder.state !== 'closed') decoder.close();
    if (!accel.length) { lastError = `codec ${codecOf(config)} not supported`; return; }
    decoder = new VideoDecoder({
      output: f => {
        ctx.drawImage(f, 0, 0, canvas.width, canvas.height);
        f.close();
        frames++;
        if (!live) {
          live = true;
          overlay.hidden = true;
          status(d.sLive, 'live');
          sw.disabled = false;
        }
      },
      error: e => {
        lastError = e.message || String(e);
        console.warn('screen decoder:', lastError);
        if (ws && config) { accelIdx = (accelIdx + 1) % accel.length; configure(); send({ t: 'keyframe' }); }
      },
    });
    try {
      decoder.configure({ codec: codecOf(config), optimizeForLatency: true, hardwareAcceleration: accel[accelIdx] });
    } catch (e) {
      lastError = e.message;
    }
    waitKey = true;
  }
  function packet(buf) {
    const dv = new DataView(buf), kind = dv.getUint8(0), key = dv.getUint8(1) & 1;
    const data = new Uint8Array(buf, 10);
    bytes += buf.byteLength;
    packets++;
    if (kind === 0) {
      const m = JSON.parse(new TextDecoder().decode(data));
      if (canvas.width !== m.w || canvas.height !== m.h) { canvas.width = m.w; canvas.height = m.h; }
      stage.dataset.orientation = m.w >= m.h ? 'landscape' : 'portrait';
      waitKey = true;
    } else if (kind === 1) {
      const fresh = !config || codecOf(config) !== codecOf(data);
      config = constrained(data.slice());
      if (fresh) chooseAccel().then(() => { configure(); send({ t: 'keyframe' }); }); else configure();   // the key frame went by meanwhile
    } else if (kind === 2 && decoder && decoder.state === 'configured') {
      if (waitKey && !key) return;
      if (decoder.decodeQueueSize > 8 && !key) {     // falling behind: skip to the next key frame
        waitKey = true;
        send({ t: 'keyframe' });
        return;
      }
      let chunk = data;
      if (key) {
        waitKey = false;
        chunk = new Uint8Array(config.length + data.length);
        chunk.set(config); chunk.set(data, config.length);
      }
      decoder.decode(new EncodedVideoChunk({ type: key ? 'key' : 'delta', timestamp: Number(dv.getBigUint64(2)), data: chunk }));
    }
  }

  setInterval(() => {
    if (live) stats.textContent = `${frames} fps · ${(bytes * 8 / 1e6).toFixed(1)} Mbit/s`;
    frames = 0; bytes = 0;
  }, 1000);

  // ---- connection ----
  function connect() {
    if (!('VideoDecoder' in window)) { show(d.eCodec, { spin: false }); status(d.sClosed); return; }
    live = false; config = null; waitKey = true; packets = 0; lastError = '';
    setControl(false, false);
    sw.disabled = true;
    show(d.sConnecting);
    status(d.sConnecting);
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const sock = new WebSocket(`${proto}//${location.host}${d.ws}?q=${quality}`);
    ws = sock;
    sock.binaryType = 'arraybuffer';
    sock.onmessage = e => {
      if (ws !== sock) return;
      if (typeof e.data !== 'string') { packet(e.data); return; }
      const m = JSON.parse(e.data);
      if (m.t === 'linked') {
        show(d.sWaiting); status(d.sWaiting);
        linkedAt = performance.now();
        clearInterval(watchdog);
        watchdog = setInterval(() => {                // nothing on screen yet: ask again, then say why
          if (live || ws !== sock) { clearInterval(watchdog); return; }
          const s = (performance.now() - linkedAt) / 1000;
          if (s > 4 && accel.length > 1 && config) { accelIdx = (accelIdx + 1) % accel.length; configure(); }
          send({ t: 'keyframe' });
          if (s > 12) {
            const why = !packets ? d.eNoPackets : !config ? d.eNoConfig
              : d.eNoDecode.replace('{codec}', codecOf(config)).replace('{error}', lastError || '—');
            show(why, { spin: false, retry: true });
          }
        }, 3000);
      }
      else if (m.t === 'control') setControl(m.on, false);
      else if (m.t === 'error') {
        end(m.msg === 'offline' ? d.eOffline : m.msg === 'busy' ? d.eBusy.replace('{by}', m.by || '?') : m.msg);
      }
    };
    sock.onclose = e => { if (ws === sock) end(e.code === 4403 ? d.eDenied : d.sClosed); };
  }
  function end(text) {
    clearInterval(watchdog);
    const was = ws;
    ws = null;
    if (was && was.readyState <= 1) was.close();
    if (decoder && decoder.state !== 'closed') decoder.close();
    decoder = null; live = false;
    setControl(false, false);
    sw.disabled = true;
    stats.textContent = '';
    status(d.sClosed);
    show(text, { spin: false, retry: true });
  }
  reconnect.addEventListener('click', connect);

  // ---- control ----
  function setControl(on, tell = true) {
    control = on;
    sw.checked = on;
    stage.dataset.control = on ? 'on' : 'off';
    help.textContent = on ? help.dataset.on : help.dataset.off;
    keys.forEach(b => { b.disabled = !on; });
    if (tell) send({ t: 'control', on });
    if (on) canvas.focus();
  }
  sw.addEventListener('change', () => setControl(sw.checked));
  keys.forEach(b => b.addEventListener('click', () => { if (control) send({ t: 'key', key: b.dataset.key }); }));

  const at = e => {
    const r = canvas.getBoundingClientRect();
    return { x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)) };
  };
  let down = false, pendingMove = null;
  canvas.addEventListener('pointerdown', e => {
    if (!control || e.button !== 0) return;
    e.preventDefault();
    canvas.focus();
    canvas.setPointerCapture(e.pointerId);
    down = true;
    send({ t: 'touch', a: 'down', ...at(e) });
  });
  canvas.addEventListener('pointermove', e => {
    if (!control || !down) return;
    const first = pendingMove === null;
    pendingMove = at(e);
    if (first) {
      requestAnimationFrame(() => {
        if (pendingMove && down) send({ t: 'touch', a: 'move', ...pendingMove });
        pendingMove = null;
      });
    }
  });
  const up = e => {
    if (!down) return;
    down = false; pendingMove = null;
    send({ t: 'touch', a: 'up', ...at(e) });
  };
  canvas.addEventListener('pointerup', up);
  canvas.addEventListener('pointercancel', up);
  canvas.addEventListener('contextmenu', e => {           // right click: Back, as in scrcpy
    if (!control) return;
    e.preventDefault();
    send({ t: 'key', key: 'back' });
  });
  let wheelAt = 0;
  canvas.addEventListener('wheel', e => {
    if (!control) return;
    e.preventDefault();
    const now = performance.now();
    if (now - wheelAt < 40) return;
    wheelAt = now;
    send({ t: 'scroll', ...at(e), dy: e.deltaY > 0 ? -1 : 1 });
  }, { passive: false });

  const SPECIAL = { Enter: 'enter', Backspace: 'del', Delete: 'fwd_del', Tab: 'tab', Escape: 'escape', ArrowUp: 'up',
    ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right', PageUp: 'page_up', PageDown: 'page_down', Home: 'move_home', End: 'move_end' };
  canvas.addEventListener('keydown', e => {
    if (!control) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'v') return;       // paste: below
    if (SPECIAL[e.key]) { e.preventDefault(); send({ t: 'key', key: SPECIAL[e.key] }); }
    else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); send({ t: 'text', s: e.key }); }
  });
  canvas.addEventListener('paste', e => {
    if (!control) return;
    const text = e.clipboardData.getData('text/plain').slice(0, 500);
    if (text) { e.preventDefault(); send({ t: 'text', s: text }); }
  });

  // ---- quality, frame, full screen ----
  const seg = $('[data-quality]');
  const markQuality = () => seg.querySelectorAll('button').forEach(b => b.setAttribute('aria-selected', b.dataset.q === quality ? 'true' : 'false'));
  markQuality();
  seg.addEventListener('click', e => {
    const b = e.target.closest('button[data-q]');
    if (!b) return;
    quality = b.dataset.q;
    localStorage.setItem('lvs-screen-q', quality);
    markQuality();
    send({ t: 'quality', q: quality });
  });
  $('[data-shot]').addEventListener('click', () => {
    if (!live) return;
    canvas.toBlob(b => {
      const a = document.createElement('a');
      const ts = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-');
      a.href = URL.createObjectURL(b);
      a.download = `${d.shotName}-${ts}.png`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    }, 'image/png');
  });
  $('[data-full]').addEventListener('click', () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else stage.requestFullscreen?.();
  });

  window.addEventListener('pagehide', () => { const was = ws; ws = null; if (was) was.close(); });
  connect();
})();
