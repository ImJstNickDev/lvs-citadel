// Images → OS releases (Owner): a release package (.zip) dropped or chosen here is uploaded in
// pieces, each one retried on its own, so a large file passes reverse proxies with a request
// size limit and survives a short network loss. Choosing the same file again after a reload
// resumes where it stopped (the server keeps what it received). Once complete, the worker
// imports it and the list below follows it like a build.
(() => {
  const box = document.getElementById('release-add');
  if (!box) return;
  const d = box.dataset;
  const drop = box.querySelector('[data-release-drop]');
  const input = box.querySelector('[data-release-file]');
  const live = box.querySelector('[data-upload-live]');
  const bar = live.querySelector('progress');
  const fmt = (s, o) => String(s || '').replace(/\{(\w+)\}/g, (_, k) => (o[k] ?? ''));
  const mb = n => n >= 1e9 ? `${(n / 1e9).toFixed(2)} GB` : `${Math.round(n / 1e6)} MB`;     // as the pages' sizes
  const left = s => (s < 60 ? `${Math.max(5, Math.round(s / 5) * 5)} s` : `${Math.ceil(s / 60)} min`);
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  let current = null;                       // {id, cancelled}

  async function api(url, body) {
    const r = await fetch(url, {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRF-Token': d.csrf, Accept: 'application/json'},
      body: JSON.stringify(body || {})});
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || r.status);
    return j;
  }

  // one piece, with upload progress inside it; resolves to the server's new offset
  function put(id, offset, blob, onLoaded) {
    return new Promise((resolve, reject) => {
      const x = new XMLHttpRequest();
      x.open('PUT', `/images/releases/uploads/${id}?offset=${offset}`);
      x.setRequestHeader('X-CSRF-Token', d.csrf);
      x.setRequestHeader('Content-Type', 'application/octet-stream');
      x.upload.onprogress = e => onLoaded(e.loaded);
      x.onload = () => {
        let j = {};
        try { j = JSON.parse(x.responseText); } catch (e) { /* not JSON */ }
        if ((x.status === 200 || x.status === 409) && typeof j.offset === 'number') resolve(j.offset);
        else reject(new Error(String(x.status)));
      };
      x.onerror = x.ontimeout = () => reject(new Error('network'));
      x.send(blob);
    });
  }

  function paint(name, done, total, started, base) {
    live.hidden = false;
    live.querySelector('[data-ul-name]').textContent = name;
    bar.value = Math.round((done / total) * 1000);
    live.querySelector('[data-ul-pct]').textContent = `${Math.floor((done / total) * 100)}%`;
    live.querySelector('[data-ul-of]').textContent = fmt(d.tOf, {done: mb(done), total: mb(total)});
    const secs = (performance.now() - started) / 1000;
    const speed = secs > 1 ? (done - base) / secs : 0;
    live.querySelector('[data-ul-speed]').textContent = speed ? fmt(d.tSpeed, {speed: `${mb(speed)}/s`}) : '';
    live.querySelector('[data-ul-eta]').textContent = speed > 0 ? fmt(d.tEta, {time: left((total - done) / speed)}) : '';
    document.title = `${Math.floor((done / total) * 100)}% · ${document.title.replace(/^\d+% · /, '')}`;
  }

  async function upload(file) {
    if (!/\.zip$/i.test(file.name)) {
      live.hidden = false;
      live.querySelector('[data-ul-name]').textContent = file.name;
      live.querySelector('[data-ul-of]').textContent = d.tNotZip;
      return;
    }
    if (current) return;
    drop.classList.add('busy');
    try {
      const start = await api('/images/releases/uploads', {name: file.name, size: file.size});
      current = {id: start.id, cancelled: false};
      let offset = start.offset;
      const t0 = performance.now(), base = offset;
      if (offset > 0) live.querySelector('[data-ul-of]').textContent = fmt(d.tResumed, {done: mb(offset)});
      paint(file.name, offset, file.size, t0, base);
      while (offset < file.size) {
        if (current.cancelled) return;
        const end = Math.min(offset + start.chunk, file.size);
        for (let attempt = 0; ; attempt++) {
          try {
            offset = await put(start.id, offset, file.slice(offset, end),
                               loaded => paint(file.name, offset + loaded, file.size, t0, base));
            break;
          } catch (e) {
            if (attempt >= 5 || current.cancelled) throw e;
            await sleep(1000 * 2 ** attempt);           // 1, 2, 4, 8, 16 s
          }
        }
        paint(file.name, offset, file.size, t0, base);
      }
      live.querySelector('[data-ul-of]').textContent = d.tChecking;
      await api(`/images/releases/uploads/${start.id}/finish`);
      location.reload();
    } catch (e) {
      live.hidden = false;
      live.querySelector('[data-ul-of]').textContent = d.tFailed;
      live.querySelector('[data-ul-eta]').textContent = live.querySelector('[data-ul-speed]').textContent = '';
    } finally {
      drop.classList.remove('busy');
      if (current && !current.cancelled) current = null;
    }
  }

  live.querySelector('[data-ul-cancel]').addEventListener('click', async () => {
    if (!current) { live.hidden = true; return; }
    current.cancelled = true;
    const body = new URLSearchParams({csrf: d.csrf});
    await fetch(`/images/releases/imports/${current.id}/delete`, {method: 'POST', credentials: 'same-origin', body});
    location.reload();
  });

  drop.addEventListener('click', () => input.click());
  drop.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); } });
  input.addEventListener('change', () => { if (input.files[0]) upload(input.files[0]); input.value = ''; });
  ['dragenter', 'dragover'].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.add('over'); }));
  ['dragleave', 'drop'].forEach(t => drop.addEventListener(t, () => drop.classList.remove('over')));
  drop.addEventListener('drop', e => {
    e.preventDefault();
    const f = e.dataTransfer.files[0];
    if (f) upload(f);
  });
})();
