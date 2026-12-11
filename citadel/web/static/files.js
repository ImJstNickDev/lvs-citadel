// File manager of a tablet's shared storage (licenses/files.html; Citadel: remote_files.py).
// Grid and list views, selection with click / Ctrl / Shift / a rectangle / the keyboard,
// drag and drop (files and folders from the computer, items onto folders, the path or the
// places to move them, a file out to the desktop in Chromium), uploads with progress,
// downloads (several or folders as a zip), previews, rename, move, delete.
(() => {
  const root = document.getElementById('fm');
  if (!root) return;
  const base = root.dataset.base;
  const csrf = root.dataset.csrf;
  const maxUpload = Number(root.dataset.maxUpload);
  const T = JSON.parse(document.getElementById('fm-i18n').textContent);
  const lang = document.documentElement.lang || 'it';
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const ICON = {};
  $$('[data-i]', $('template[data-icons]').content).forEach(s => { ICON[s.dataset.i] = s.innerHTML; });
  const fmt = (s, o) => String(s).replace(/\{(\w+)\}/g, (_, k) => (o[k] ?? ''));
  const plural = (n, one, many, o = {}) => fmt(n === 1 ? one : many, {n: n.toLocaleString(lang), ...o});
  const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;

  const view = $('[data-view-area]', root);
  const itemsEl = $('[data-items]', root);
  const emptyEl = $('[data-empty]', root);
  const marquee = $('[data-marquee]', root);
  const dropEl = $('[data-drop]', root);
  const main = $('.fm-main', root);

  // ------------------------------------------------------------------ helpers

  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  function size(b) {
    let i = 0;
    while (b >= 1024 && i < units.length - 1) { b /= 1024; i++; }
    return (i === 0 ? b : b.toLocaleString(lang, {maximumFractionDigits: b < 10 ? 1 : 0})) + ' ' + units[i];
  }
  const dateFmt = new Intl.DateTimeFormat(lang, {dateStyle: 'medium', timeStyle: 'short'});
  const date = ms => (ms > 0 ? dateFmt.format(new Date(ms)) : '—');
  const join = (dir, name) => (dir === '/' ? '' : dir) + '/' + name;
  const parent = p => p.replace(/\/[^/]*$/, '') || '/';
  const baseName = p => p.slice(p.lastIndexOf('/') + 1);
  const ext = n => (n.includes('.') ? n.slice(n.lastIndexOf('.') + 1).toLowerCase() : '');
  const KINDS = {
    image: 'jpg jpeg png gif webp bmp heic heif', video: 'mp4 mkv webm mov 3gp', audio: 'mp3 m4a aac ogg opus flac wav',
    text: 'txt log md json xml csv ini conf cfg properties yaml yml sh rc prop html htm css js kt java py svg',
    zip: 'zip gz xz 7z rar tar lvsbak', apk: 'apk',
  };
  const KIND_OF = {};
  Object.entries(KINDS).forEach(([k, v]) => v.split(' ').forEach(x => { KIND_OF[x] = k; }));
  const kind = e => (e.d ? 'folder' : KIND_OF[ext(e.n)] || 'file');
  const VIEWABLE = new Set(['image', 'video', 'audio', 'text']);
  const THUMBS = new Set(['jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp', 'heic', 'heif', 'mp4', 'mkv', 'webm', 'mov', '3gp']);
  const getUrl = (paths, more = '') => base + '/get?' + paths.map(p => 'p=' + encodeURIComponent(p)).join('&') + more;
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };

  function errText(e) {
    const s = String(e || '');
    const map = [[/^offline$|went offline|no answer from the tablet/, T.e_offline], [/^exists/, T.e_exists], [/not found/, T.e_not_found],
      [/space/, T.e_space], [/bad name/, T.e_bad_name], [/inside itself/, T.e_inside], [/LVS Logs 1\.5|not installed/, T.e_old],
      [/too many/, T.e_busy]];
    for (const [re, t] of map) if (re.test(s)) return t;
    return s || T.error;
  }

  async function api(op, args = {}) {
    let r, j = null;
    try {
      r = await fetch(base + '/op', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
        body: JSON.stringify({op, ...args})});
      j = await r.json();
    } catch (e) {
      throw new Error(r ? T.error : T.e_offline);
    }
    if (!r.ok || !j || !j.ok) throw new Error(errText(j && j.error));
    return j.data || {};
  }

  // ------------------------------------------------------------------ toasts

  let toastBox = null;
  function toast(text, bad = false) {
    if (!toastBox) { toastBox = el('div', 'fm-toasts'); document.body.append(toastBox); }
    const t = el('div', 'fm-toast' + (bad ? ' bad' : ''));
    t.innerHTML = bad ? ICON.alert : ICON.check;
    t.append(el('span', '', text));
    toastBox.append(t);
    setTimeout(() => { t.classList.add('out'); setTimeout(() => t.remove(), 260); }, bad ? 6000 : 3200);
  }

  // ------------------------------------------------------------------ state

  const saved = (k, d) => { try { return localStorage.getItem('fm.' + k) ?? d; } catch (e) { return d; } };
  const save = (k, v) => { try { localStorage.setItem('fm.' + k, v); } catch (e) { /* private mode */ } };
  const st = {
    path: '/', entries: [], shown: [], sel: new Set(), anchor: null, focus: null, back: [], fwd: [],
    view: saved('view', 'grid'), hidden: saved('hidden', '0') === '1',
    sortKey: saved('sortKey', 'name'), sortDir: Number(saved('sortDir', '1')), filter: '', dragging: null,
  };

  // ------------------------------------------------------------------ loading and rendering

  let loadSeq = 0, spinT = 0;
  function loading(on) {
    clearTimeout(spinT);
    if (on) spinT = setTimeout(() => root.classList.add('is-loading'), 180);
    else root.classList.remove('is-loading');
  }

  async function load(path, how = 'same', {keep = false, flash = []} = {}) {
    const seq = ++loadSeq;
    loading(true);
    try {
      const d = await api('ls', {path});
      if (seq !== loadSeq) return;
      const changed = d.path !== st.path;
      st.path = d.path;
      st.entries = d.entries || [];
      showSpace(d);
      if (!keep || changed) { st.sel.clear(); st.anchor = null; st.focus = null; }
      else {
        const names = new Set(st.entries.map(e => e.n));
        [...st.sel].forEach(n => { if (!names.has(n)) st.sel.delete(n); });
      }
      if (changed) { st.filter = ''; $('[data-fm-filter]', root).value = ''; }
      render(how, new Set(flash));
      try { history.replaceState(null, '', '#' + encodeURI(st.path)); } catch (e) { /* ignore */ }
    } catch (e) {
      if (seq !== loadSeq) return;
      if (how !== 'same' && st.back.length && st.back[st.back.length - 1] === st.path) { /* stay */ }
      if (!st.entries.length || how === 'same') showProblem(e.message);
      else toast(e.message, true);
    } finally {
      if (seq === loadSeq) loading(false);
    }
  }

  function go(path, how) {
    if (path === st.path) return;
    st.back.push(st.path);
    st.fwd = [];
    const deeper = path.startsWith(st.path === '/' ? '/' : st.path + '/');
    load(path, how || (deeper ? 'fwd' : 'back'));
  }

  function showSpace(d) {
    if (!d.total) return;
    const box = $('[data-space]', root);
    box.hidden = false;
    const used = d.total - d.free;
    requestAnimationFrame(() => { $('[data-space-fill]', box).style.width = (100 * used / d.total).toFixed(1) + '%'; });
    box.classList.toggle('low', d.free / d.total < 0.1);
    $('[data-space-text]', box).textContent = fmt(T.space, {free: size(d.free), total: size(d.total)});
  }

  function visible() {
    const f = st.filter.trim().toLowerCase();
    const list = st.entries.filter(e => (st.hidden || !e.h) && (!f || e.n.toLowerCase().includes(f)));
    const coll = new Intl.Collator(lang, {numeric: true, sensitivity: 'base'});
    const key = st.sortKey, dir = st.sortDir;
    list.sort((a, b) => {
      if (!!a.d !== !!b.d) return a.d ? -1 : 1;
      let r = 0;
      if (key === 'size') r = (a.d ? a.c : a.s) - (b.d ? b.c : b.s);
      else if (key === 'date') r = a.m - b.m;
      return (r || coll.compare(a.n, b.n)) * dir;
    });
    return list;
  }

  function crumbs(box, path, onGo, drop) {
    box.textContent = '';
    const parts = path === '/' ? [] : path.slice(1).split('/');
    const add = (label, p, last) => {
      const li = el('li');
      const b = el('button', 'fm-crumb' + (last ? ' current' : ''), label);
      b.type = 'button';
      b.dataset.path = p;
      if (drop) b.dataset.dropFolder = p;
      b.addEventListener('click', () => onGo(p));
      li.append(b);
      box.append(li);
    };
    add(T.internal, '/', !parts.length);
    parts.forEach((p, i) => add(p, '/' + parts.slice(0, i + 1).join('/'), i === parts.length - 1));
    box.scrollLeft = box.scrollWidth;
  }

  function item(e, i) {
    const k = kind(e);
    const p = join(st.path, e.n);
    const it = el('div', 'fm-item k-' + k + (e.h ? ' hidden-file' : ''));
    it.setAttribute('role', 'option');
    it.draggable = true;
    it.tabIndex = -1;
    it.dataset.name = e.n;
    it.dataset.path = p;
    if (e.d) it.dataset.dropFolder = p;
    it.style.setProperty('--i', Math.min(i, 28));
    const th = el('span', 'fm-thumb');
    th.innerHTML = ICON[k === 'folder' ? 'folder' : k] || ICON.file;
    if (!e.d && THUMBS.has(ext(e.n)) && e.s > 0) {
      th.dataset.thumb = p;
      thumbs.observe(th);
    }
    const name = el('span', 'fm-name', e.n);
    name.title = e.n;
    const sz = el('span', 'fm-size', e.d ? plural(e.c, T.folder_1, T.folder_items) : size(e.s));
    const dt = el('span', 'fm-date', date(e.m));
    const chk = el('span', 'fm-check');
    chk.innerHTML = ICON.check;
    it.append(chk, th, name, sz, dt);
    return it;
  }

  function render(how = 'same', flash = new Set()) {
    st.shown = visible();
    root.classList.toggle('fm-list', st.view === 'list');
    root.classList.toggle('fm-grid', st.view !== 'list');
    const frag = document.createDocumentFragment();
    st.shown.forEach((e, i) => {
      const it = item(e, i);
      if (flash.has(e.n)) it.classList.add('fm-new');
      frag.append(it);
    });
    itemsEl.replaceChildren(frag);
    if (!reduced && how !== 'none') {
      itemsEl.classList.remove('anim-fwd', 'anim-back', 'anim-same');
      void itemsEl.offsetWidth;
      itemsEl.classList.add('anim-' + how);
    }
    if (how === 'fwd' || how === 'back') view.scrollTop = 0;
    crumbs($('[data-crumbs]', root), st.path, p => go(p), true);
    $$('[data-place]', root).forEach(b => {
      b.classList.toggle('active', b.dataset.place === st.path);
      b.dataset.dropFolder = b.dataset.place;
    });
    $('[data-act="back"]', root).disabled = !st.back.length;
    $('[data-act="forward"]', root).disabled = !st.fwd.length;
    $('[data-act="up"]', root).disabled = st.path === '/';
    $$('[data-sort]', root).forEach(b => {
      const on = b.dataset.sort === st.sortKey;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', String(on));
      b.dataset.dir = on ? (st.sortDir > 0 ? 'up' : 'down') : '';
    });
    $$('[data-view]', root).forEach(b => b.classList.toggle('active', b.dataset.view === st.view));
    const hid = $('[data-act="hidden"]', root);
    hid.setAttribute('aria-pressed', String(st.hidden));
    hid.classList.toggle('active', st.hidden);
    const empty = !st.shown.length;
    emptyEl.hidden = !empty;
    $('[data-act="retry"]', emptyEl).hidden = true;
    emptyEl.classList.remove('problem');
    if (empty) {
      const filtered = st.filter.trim() || st.entries.length;
      $('[data-empty-title]', emptyEl).textContent = filtered ? T.no_match : T.empty;
      $('[data-empty-text]', emptyEl).textContent = filtered ? T.no_match_sub : T.empty_sub;
    }
    updateSel();
    if (flash.size) {
      const first = itemsEl.querySelector('.fm-new');
      if (first) first.scrollIntoView({block: 'nearest', behavior: reduced ? 'auto' : 'smooth'});
    }
  }

  function showProblem(msg) {
    st.entries = [];
    st.shown = [];
    itemsEl.replaceChildren();
    emptyEl.hidden = false;
    emptyEl.classList.add('problem');
    const offline = msg === T.e_offline;
    $('[data-empty-title]', emptyEl).textContent = offline ? T.offline : T.error;
    $('[data-empty-text]', emptyEl).textContent = offline ? T.offline_sub : msg;
    $('[data-act="retry"]', emptyEl).hidden = false;
    updateSel();
  }

  // ------------------------------------------------------------------ thumbnails

  const thumbCache = new Map();
  const thumbQueue = [];
  let thumbActive = 0;
  const thumbs = new IntersectionObserver(list => {
    list.forEach(x => {
      if (!x.isIntersecting) return;
      thumbs.unobserve(x.target);
      const p = x.target.dataset.thumb;
      if (thumbCache.has(p)) { showThumb(x.target, thumbCache.get(p)); return; }
      thumbQueue.push(x.target);
    });
    pumpThumbs();
  }, {root: view, rootMargin: '200px'});

  function pumpThumbs() {
    while (thumbActive < 3 && thumbQueue.length) {
      const t = thumbQueue.shift();
      if (!t.isConnected) continue;
      const p = t.dataset.thumb;
      thumbActive++;
      fetch(base + '/thumb?size=256&path=' + encodeURIComponent(p))
        .then(r => (r.status === 200 ? r.blob() : null))
        .then(b => {
          const url = b ? URL.createObjectURL(b) : '';
          thumbCache.set(p, url);
          if (t.isConnected) showThumb(t, url);
        })
        .catch(() => {})
        .finally(() => { thumbActive--; pumpThumbs(); });
    }
  }

  function showThumb(t, url) {
    if (!url) return;
    const img = new Image();
    img.alt = '';
    img.draggable = false;
    img.onload = () => { t.classList.add('has-img'); };
    img.src = url;
    t.append(img);
  }

  // ------------------------------------------------------------------ selection

  const itemOf = name => itemsEl.querySelector(`.fm-item[data-name="${CSS.escape(name)}"]`);
  const selPaths = () => st.shown.filter(e => st.sel.has(e.n)).map(e => join(st.path, e.n));
  const selEntries = () => st.shown.filter(e => st.sel.has(e.n));

  function updateSel() {
    for (const it of itemsEl.children) {
      const on = st.sel.has(it.dataset.name);
      it.classList.toggle('selected', on);
      it.setAttribute('aria-selected', String(on));
      it.classList.toggle('focus', it.dataset.name === st.focus);
    }
    const n = [...st.sel].filter(x => st.shown.some(e => e.n === x)).length;
    root.classList.toggle('has-sel', n > 0);
    $('[data-sel-count]', root).textContent = n ? plural(n, T.selected_1, T.selected_n) : '';
    $('[data-act="rename"]', root).disabled = n !== 1;
  }

  function selectOnly(name) {
    st.sel = new Set(name ? [name] : []);
    st.anchor = name;
    st.focus = name;
    updateSel();
  }

  function selectRange(to, add) {
    const names = st.shown.map(e => e.n);
    const a = names.indexOf(st.anchor ?? to), b = names.indexOf(to);
    if (!add) st.sel.clear();
    names.slice(Math.min(a, b), Math.max(a, b) + 1).forEach(n => st.sel.add(n));
    st.focus = to;
    updateSel();
  }

  let downHandled = false;
  itemsEl.addEventListener('pointerdown', e => {
    const it = e.target.closest('.fm-item');
    if (!it || e.button !== 0) return;
    const n = it.dataset.name;
    downHandled = true;
    view.focus({preventScroll: true});
    if (e.shiftKey) selectRange(n, e.ctrlKey || e.metaKey);
    else if (e.ctrlKey || e.metaKey) {
      if (st.sel.has(n)) st.sel.delete(n); else st.sel.add(n);
      st.anchor = n; st.focus = n;
      updateSel();
    } else if (!st.sel.has(n)) selectOnly(n);
    else downHandled = false;                         // a selected item: drag them all, or a click picks it alone
  });
  itemsEl.addEventListener('click', e => {
    const it = e.target.closest('.fm-item');
    if (!it || downHandled || e.shiftKey || e.ctrlKey || e.metaKey) return;
    selectOnly(it.dataset.name);
  });
  itemsEl.addEventListener('dblclick', e => {
    const it = e.target.closest('.fm-item');
    if (it) open(st.shown.find(x => x.n === it.dataset.name));
  });

  // rectangle selection on the empty space
  view.addEventListener('pointerdown', e => {
    if (e.button !== 0 || e.target.closest('.fm-item, button, input, a')) return;
    const r0 = view.getBoundingClientRect();
    if (e.clientX > r0.left + view.clientWidth) return;                 // the scroll bar
    e.preventDefault();
    view.focus({preventScroll: true});
    const keep = e.ctrlKey || e.metaKey || e.shiftKey;
    const start = new Set(keep ? st.sel : []);
    const sx = e.clientX - r0.left + view.scrollLeft, sy = e.clientY - r0.top + view.scrollTop;
    const boxes = [...itemsEl.children].map(it => ({n: it.dataset.name, x: it.offsetLeft, y: it.offsetTop, w: it.offsetWidth, h: it.offsetHeight}));
    let moved = false, lastX = e.clientX, lastY = e.clientY, scrollT = 0;
    view.setPointerCapture(e.pointerId);
    const update = () => {
      const r = view.getBoundingClientRect();
      const x = lastX - r.left + view.scrollLeft, y = lastY - r.top + view.scrollTop;
      const x1 = Math.min(sx, x), y1 = Math.min(sy, y), x2 = Math.max(sx, x), y2 = Math.max(sy, y);
      if (!moved && Math.hypot(x - sx, y - sy) < 5) return;
      moved = true;
      marquee.hidden = false;
      Object.assign(marquee.style, {left: x1 + 'px', top: y1 + 'px', width: (x2 - x1) + 'px', height: (y2 - y1) + 'px'});
      const sel = new Set(start);
      boxes.forEach(b => { if (b.x < x2 && b.x + b.w > x1 && b.y < y2 && b.y + b.h > y1) sel.add(b.n); });
      st.sel = sel;
      updateSel();
    };
    const auto = () => {
      const r = view.getBoundingClientRect();
      const d = lastY < r.top + 36 ? -14 : lastY > r.bottom - 36 ? 14 : 0;
      if (d) { view.scrollTop += d; update(); }
      scrollT = requestAnimationFrame(auto);
    };
    scrollT = requestAnimationFrame(auto);
    const move = ev => { lastX = ev.clientX; lastY = ev.clientY; update(); };
    const up = () => {
      cancelAnimationFrame(scrollT);
      view.removeEventListener('pointermove', move);
      view.removeEventListener('pointerup', up);
      view.removeEventListener('pointercancel', up);
      marquee.hidden = true;
      if (!moved && !keep) selectOnly(null);
    };
    view.addEventListener('pointermove', move);
    view.addEventListener('pointerup', up);
    view.addEventListener('pointercancel', up);
  });

  // ------------------------------------------------------------------ opening, preview, download

  function open(e) {
    if (!e) return;
    const p = join(st.path, e.n);
    if (e.d) go(p, 'fwd');
    else if (VIEWABLE.has(kind(e))) preview(e);
    else download([p]);
  }

  async function download(paths) {
    if (!paths.length) return;
    try {
      await api('stat', {paths});                   // errors here, not as a downloaded error page
    } catch (e) {
      toast(e.message, true);
      return;
    }
    const a = el('a');
    a.href = getUrl(paths);
    a.download = '';
    document.body.append(a);
    a.click();
    a.remove();
    const label = paths.length === 1 ? baseName(paths[0]) : plural(paths.length, T.items_1, T.items_n);
    toast(fmt(T.tr_download, {name: label}));
  }

  const pv = $('#fm-dlg-preview');
  let pvList = [], pvAt = 0;
  function preview(e) {
    pvList = st.shown.filter(x => !x.d && VIEWABLE.has(kind(x)));
    pvAt = Math.max(0, pvList.indexOf(e));
    showPreview(0);
    if (!pv.open) window.lvsDialog.open(pv);
  }

  async function showPreview(dir) {
    const e = pvList[pvAt];
    if (!e) return;
    const stage = $('[data-pv-stage]', pv);
    const p = join(st.path, e.n);
    $('[data-pv-name]', pv).textContent = e.n;
    $('[data-pv-meta]', pv).textContent = `${size(e.s)} · ${date(e.m)}` + (pvList.length > 1 ? ` · ${pvAt + 1}/${pvList.length}` : '');
    $('[data-pv-prev]', pv).hidden = pvAt === 0;
    $('[data-pv-next]', pv).hidden = pvAt >= pvList.length - 1;
    pv.dataset.path = p;
    const k = kind(e);
    const box = el('div', 'fm-pv-item' + (dir ? (dir > 0 ? ' from-right' : ' from-left') : ''));
    const url = getUrl([p], '&view=1');
    if (k === 'image') {
      const img = new Image();
      img.alt = e.n;
      img.onload = () => box.classList.add('ready');
      img.onerror = () => { box.replaceChildren(el('p', 'muted', T.no_preview)); box.classList.add('ready'); };
      img.src = url;
      box.append(img);
    } else if (k === 'video' || k === 'audio') {
      const m = el(k);
      m.controls = true;
      m.autoplay = true;
      m.src = url;
      box.append(m);
      box.classList.add('ready');
    } else {
      if (e.s > 2 * 1024 * 1024) {
        box.append(el('p', 'muted', T.too_big));
      } else {
        const pre = el('pre', 'fm-pv-text');
        box.append(pre);
        fetch(url).then(r => (r.ok ? r.text() : Promise.reject())).then(t => { pre.textContent = t; })
          .catch(() => { pre.textContent = T.no_preview; });
      }
      box.classList.add('ready');
    }
    stage.querySelectorAll('video, audio').forEach(m => m.pause());
    stage.replaceChildren(box);
  }
  $('[data-pv-prev]', pv).addEventListener('click', () => { if (pvAt > 0) { pvAt--; showPreview(-1); } });
  $('[data-pv-next]', pv).addEventListener('click', () => { if (pvAt < pvList.length - 1) { pvAt++; showPreview(1); } });
  $('[data-pv-download]', pv).addEventListener('click', () => download([pv.dataset.path]));
  pv.addEventListener('keydown', e => {
    if (e.key === 'ArrowLeft') $('[data-pv-prev]', pv).click();
    if (e.key === 'ArrowRight') $('[data-pv-next]', pv).click();
  });
  pv.addEventListener('close', () => { $$('video, audio', pv).forEach(m => m.pause()); $('[data-pv-stage]', pv).replaceChildren(); });

  // ------------------------------------------------------------------ new folder, rename

  const nameDlg = $('#fm-dlg-name');
  const nameForm = $('[data-name-form]', nameDlg);
  let nameAction = null;
  function askName(title, label, value, action) {
    $('.dlg-titles h2', nameDlg).textContent = title;
    $('[data-name-label]', nameDlg).textContent = label;
    $('[data-name-err]', nameDlg).hidden = true;
    const input = nameForm.elements.name;
    input.value = value;
    nameAction = action;
    window.lvsDialog.open(nameDlg);
    setTimeout(() => {
      input.focus();
      const dot = value.lastIndexOf('.');
      input.setSelectionRange(0, dot > 0 ? dot : value.length);
    }, 40);
  }
  nameForm.addEventListener('submit', async e => {
    e.preventDefault();
    const name = nameForm.elements.name.value.trim();
    if (!name) return;
    const ok = $('[data-name-ok]', nameDlg);
    ok.disabled = true;
    try {
      await nameAction(name);
      window.lvsDialog.close(nameDlg);
    } catch (err) {
      const p = $('[data-name-err]', nameDlg);
      p.textContent = err.message;
      p.hidden = false;
      nameForm.classList.remove('shake');
      void nameForm.offsetWidth;
      nameForm.classList.add('shake');
    } finally {
      ok.disabled = false;
    }
  });

  function mkdir() {
    const taken = new Set(st.entries.map(e => e.n.toLowerCase()));
    let name = T.new_folder_name, i = 2;
    while (taken.has(name.toLowerCase())) name = `${T.new_folder_name} (${i++})`;
    askName(T.new_folder, T.name, name, async n => {
      const d = await api('mkdir', {path: st.path, name: n});
      const made = (d.entry && d.entry.n) || n;
      await load(st.path, 'none', {keep: false, flash: [made]});
      selectOnly(made);
    });
  }

  function rename() {
    const e = selEntries()[0];
    if (!e) return;
    askName(T.rename, T.name, e.n, async n => {
      if (n === e.n) return;
      const d = await api('rename', {path: join(st.path, e.n), name: n});
      const now = (d.entry && d.entry.n) || n;
      await load(st.path, 'none', {keep: false, flash: [now]});
      selectOnly(now);
    });
  }

  // ------------------------------------------------------------------ delete

  const delDlg = $('#fm-dlg-delete');
  function askDelete() {
    const list = selEntries();
    if (!list.length) return;
    $('.dlg-titles h2', delDlg).textContent = list.length === 1 ? fmt(T.delete_1, {name: list[0].n}) : plural(list.length, T.delete_1, T.delete_n);
    const ul = $('[data-del-list]', delDlg);
    ul.textContent = '';
    list.slice(0, 8).forEach(e => {
      const li = el('li');
      li.innerHTML = ICON[kind(e)] || ICON.file;
      li.append(el('span', '', e.n), el('span', 'muted tiny', e.d ? plural(e.c, T.folder_1, T.folder_items) : size(e.s)));
      ul.append(li);
    });
    if (list.length > 8) ul.append(el('li', 'muted small', fmt(T.leave, {n: list.length - 8})));
    delDlg._paths = list.map(e => join(st.path, e.n));
    window.lvsDialog.open(delDlg);
    setTimeout(() => $('[data-del-ok]', delDlg).focus(), 40);
  }
  $('[data-del-ok]', delDlg).addEventListener('click', async () => {
    const paths = delDlg._paths || [];
    window.lvsDialog.close(delDlg);
    await removeAnimated(paths.map(baseName), () => api('delete', {paths}));
  });

  async function removeAnimated(names, action) {
    const els = names.map(itemOf).filter(Boolean);
    els.forEach(it => it.classList.add('fm-out'));
    try {
      await Promise.all([action(), new Promise(r => setTimeout(r, reduced ? 0 : 260))]);
      st.sel.clear();
      await load(st.path, 'none');
    } catch (e) {
      els.forEach(it => it.classList.remove('fm-out'));
      toast(e.message, true);
    }
  }

  // ------------------------------------------------------------------ move

  async function move(paths, to) {
    paths = paths.filter(p => parent(p) !== to && to !== p && !to.startsWith(p + '/'));
    if (!paths.length) return;
    const names = paths.filter(p => parent(p) === st.path).map(baseName);
    await removeAnimated(names, () => api('move', {paths, to}));
    toast(fmt(T.moved, {what: paths.length === 1 ? baseName(paths[0]) : plural(paths.length, T.items_1, T.items_n),
      to: to === '/' ? T.internal : baseName(to)}));
  }

  const mvDlg = $('#fm-dlg-move');
  let mvPath = '/', mvPaths = [];
  async function mvLoad(path) {
    const list = $('[data-move-list]', mvDlg);
    list.classList.add('loading');
    try {
      const d = await api('ls', {path});
      mvPath = d.path;
      crumbs($('[data-move-crumbs]', mvDlg), mvPath, p => mvLoad(p), false);
      list.textContent = '';
      const coll = new Intl.Collator(lang, {numeric: true, sensitivity: 'base'});
      const dirs = (d.entries || []).filter(e => e.d && (st.hidden || !e.h)).sort((a, b) => coll.compare(a.n, b.n));
      dirs.forEach((e, i) => {
        const p = join(mvPath, e.n);
        const b = el('button', 'fm-move-row');
        b.type = 'button';
        b.style.setProperty('--i', Math.min(i, 20));
        b.innerHTML = ICON.folder;
        b.append(el('span', '', e.n), el('span', 'muted tiny', plural(e.c, T.folder_1, T.folder_items)));
        b.insertAdjacentHTML('beforeend', ICON.next);
        const blocked = mvPaths.some(m => p === m || p.startsWith(m + '/'));
        b.disabled = blocked;
        b.addEventListener('click', () => mvLoad(p));
        list.append(b);
      });
      if (!dirs.length) list.append(el('p', 'muted small fm-move-empty', T.empty));
      const same = mvPaths.every(m => parent(m) === mvPath);
      const inside = mvPaths.some(m => mvPath === m || mvPath.startsWith(m + '/'));
      $('[data-move-ok]', mvDlg).disabled = same || inside;
    } catch (e) {
      toast(e.message, true);
    } finally {
      list.classList.remove('loading');
    }
  }
  function askMove() {
    mvPaths = selPaths();
    if (!mvPaths.length) return;
    $('[data-sub]', mvDlg).textContent = fmt(T.move_sub, {what: mvPaths.length === 1 ? baseName(mvPaths[0]) : plural(mvPaths.length, T.items_1, T.items_n)});
    window.lvsDialog.open(mvDlg);
    mvLoad(st.path);
  }
  $('[data-move-ok]', mvDlg).addEventListener('click', () => {
    window.lvsDialog.close(mvDlg);
    move(mvPaths, mvPath);
  });

  // ------------------------------------------------------------------ uploads

  const trBox = $('[data-transfers]');
  const trList = $('[data-tr-list]', trBox);
  const jobs = [];
  let active = 0, refreshT = 0, hideT = 0;
  const CONCURRENCY = 2;

  function trRender(job) {
    if (!job.li) {
      job.li = el('li', 'fm-tr');
      job.li.innerHTML = `<span class="fm-tr-ico">${ICON.upload}</span><div class="fm-tr-body"><div class="fm-tr-top"><strong></strong><span class="tiny muted"></span></div><div class="fm-tr-bar"><span></span></div></div>`;
      const x = el('button', 'icon-btn fm-tr-x');
      x.type = 'button';
      x.innerHTML = ICON.x;
      x.addEventListener('click', () => cancel(job));
      job.li.append(x);
      $('strong', job.li).textContent = job.label;
      trList.prepend(job.li);
      trBox.hidden = false;
      requestAnimationFrame(() => trBox.classList.add('open'));
    }
    const pct = job.total ? Math.min(100, 100 * (job.sent + job.doneBytes) / job.total) : (job.state === 'done' ? 100 : 0);
    $('.fm-tr-bar span', job.li).style.width = pct.toFixed(1) + '%';
    job.li.className = 'fm-tr ' + job.state;
    let s;
    if (job.state === 'done') s = job.errors.length ? fmt(T.tr_failed, {n: job.errors.length}) : T.tr_done;
    else if (job.state === 'cancelled') s = T.tr_cancelled;
    else {
      const left = job.speed > 0 ? (job.total - job.sent - job.doneBytes) / job.speed : 0;
      s = (job.files.length > 1 ? fmt(T.tr_files, {done: job.done, n: job.files.length}) + ' · ' : '') + Math.floor(pct) + '%' +
        (job.speed > 0 ? ` · ${size(job.speed)}/s` + (left > 3 ? ` · ${eta(left)}` : '') : '');
    }
    $('.fm-tr-top span', job.li).textContent = s;
    if (job.state === 'done' && job.errors.length) job.li.title = job.errors.slice(0, 5).join('\n');
    const running = jobs.filter(j => j.state === 'running').length;
    $('[data-tr-title]', trBox).textContent = running ? plural(running, T.tr_uploading, T.tr_uploading) : T.tr_done;
  }
  const eta = s => (s < 60 ? `${Math.ceil(s)} s` : s < 3600 ? `${Math.ceil(s / 60)} min` : `${(s / 3600).toFixed(1)} h`);

  function cancel(job) {
    if (job.state !== 'running') { job.li.classList.add('out'); setTimeout(() => job.li.remove(), 250); return; }
    job.state = 'cancelled';
    job.queue = [];
    job.xhrs.forEach(x => x.abort());
    trRender(job);
    settle();
  }

  function settle() {
    clearTimeout(hideT);
    if (jobs.some(j => j.state === 'running')) return;
    if (jobs.every(j => !j.errors.length)) hideT = setTimeout(closeTransfers, 5000);
  }
  function closeTransfers() {
    trBox.classList.remove('open');
    setTimeout(() => {
      if (jobs.some(j => j.state === 'running')) return;
      trBox.hidden = true;
      trList.textContent = '';
      jobs.length = 0;
    }, 260);
  }
  $('[data-tr-clear]', trBox).addEventListener('click', () => {
    if (jobs.some(j => j.state === 'running')) {
      jobs.filter(j => j.state !== 'running').forEach(j => { j.li.remove(); jobs.splice(jobs.indexOf(j), 1); });
    } else closeTransfers();
  });

  function laterRefresh(dest, flash) {
    if (dest !== st.path) return;
    clearTimeout(refreshT);
    refreshT = setTimeout(() => load(st.path, 'none', {keep: true, flash}), 350);
  }

  function pump() {
    while (active < CONCURRENCY) {
      const job = jobs.find(j => j.state === 'running' && j.queue.length);
      if (!job) break;
      const f = job.queue.shift();
      active++;
      send(job, f).finally(() => {
        active--;
        if (job.state === 'running' && !job.queue.length && !job.xhrs.length) finish(job);
        pump();
      });
    }
  }

  function send(job, f) {
    return new Promise(resolve => {
      if (f.file.size > maxUpload) { job.errors.push(`${f.rel}: ${T.too_big}`); job.done++; job.doneBytes += f.file.size; trRender(job); resolve(); return; }
      const x = new XMLHttpRequest();
      job.xhrs.push(x);
      let last = 0, lastT = performance.now();
      x.upload.onprogress = ev => {
        const now = performance.now();
        const d = ev.loaded - last;
        job.sent += d;
        last = ev.loaded;
        const dt = (now - lastT) / 1000;
        if (dt > 0.25) {
          const inst = d / dt;
          job.speed = job.speed ? job.speed * 0.7 + inst * 0.3 : inst;
          lastT = now;
        }
        trRender(job);
      };
      x.onloadend = () => {
        job.xhrs.splice(job.xhrs.indexOf(x), 1);
        job.sent -= last;
        job.doneBytes += f.file.size;
        job.done++;
        let j = null;
        try { j = JSON.parse(x.responseText); } catch (e) { /* not JSON */ }
        if (job.state === 'cancelled') { /* nothing */ } else if (x.status === 200 && j && j.ok) {
          if (!job.shown) { job.shown = true; laterRefresh(job.dest, [job.label]); }
        } else job.errors.push(`${f.rel}: ${errText(j && j.error) || x.status}`);
        trRender(job);
        resolve();
      };
      x.open('PUT', `${base}/put?mode=${f.mode}&path=${encodeURIComponent(join(job.dest, f.rel))}`);
      x.setRequestHeader('X-CSRF-Token', csrf);
      x.send(f.file);
    });
  }

  async function finish(job) {
    for (const d of job.dirs.sort((a, b) => a.split('/').length - b.split('/').length)) {
      const p = join(job.dest, d);
      try { await api('mkdir', {path: parent(p), name: baseName(p)}); } catch (e) { /* already there */ }
    }
    job.state = 'done';
    job.speed = 0;
    trRender(job);
    if (job.errors.length) toast(fmt(T.tr_failed, {n: job.errors.length}) + ': ' + job.errors[0], true);
    laterRefresh(job.dest, [job.label]);
    settle();
  }

  const conflictDlg = $('#fm-dlg-conflict');
  function askConflict(name, isDir, more) {
    return new Promise(resolve => {
      $('[data-conflict-text]', conflictDlg).textContent = fmt(isDir ? T.conflict_dir : T.conflict_file, {name});
      const all = $('[data-conflict-all]', conflictDlg);
      all.checked = false;
      all.closest('label').hidden = !more;
      $('[data-conflict-all-text]', conflictDlg).textContent = fmt(T.conflict_all, {n: more});
      const rep = $('[data-choice="replace"]', conflictDlg);
      rep.textContent = isDir ? rep.dataset.mergeLabel : rep.dataset.replaceLabel;
      const done = choice => {
        conflictDlg.removeEventListener('close', onClose);
        $$('[data-choice]', conflictDlg).forEach(b => { b.onclick = null; });
        window.lvsDialog.close(conflictDlg);
        resolve({choice, all: all.checked});
      };
      const onClose = () => done('skip');
      conflictDlg.addEventListener('close', onClose);
      $$('[data-choice]', conflictDlg).forEach(b => { b.onclick = () => done(b.dataset.choice); });
      window.lvsDialog.open(conflictDlg);
      setTimeout(() => $('[data-choice="keep"]', conflictDlg).focus(), 40);
    });
  }

  function freeName(name, taken) {
    let n = name, i = 2;
    while (taken.has(n.toLowerCase())) n = `${name} (${i++})`;
    return n;
  }

  // files: [{file, rel}], dirs: relative folder paths (to create even if empty)
  async function upload(files, dirs, dest) {
    if (!files.length && !dirs.length) return;
    let listing = st.entries;
    if (dest !== st.path) {
      try { listing = (await api('ls', {path: dest})).entries || []; } catch (e) { toast(e.message, true); return; }
    }
    const taken = new Set(listing.map(e => e.n.toLowerCase()));
    const tops = new Map();
    const top = rel => rel.split('/')[0];
    files.forEach(f => {
      const t = top(f.rel);
      if (!tops.has(t)) tops.set(t, {dir: f.rel.includes('/'), files: [], dirs: []});
      tops.get(t).files.push(f);
    });
    dirs.forEach(d => {
      const t = top(d);
      if (!tops.has(t)) tops.set(t, {dir: true, files: [], dirs: []});
      tops.get(t).dirs.push(d);
    });
    const conflicts = [...tops.keys()].filter(t => taken.has(t.toLowerCase()));
    let always = null, left = conflicts.length;
    for (const [name, g] of tops) {
      let mode = 'fail', label = name;
      if (taken.has(name.toLowerCase())) {
        left--;
        const a = always || await askConflict(name, g.dir, left);
        if (a.all) always = a;
        if (a.choice === 'skip') continue;
        if (a.choice === 'replace') mode = 'replace';
        else if (g.dir) { label = freeName(name, taken); taken.add(label.toLowerCase()); }
        else mode = 'keep';
      }
      const re = rel => (label === name ? rel : label + rel.slice(name.length));
      const job = {
        label, dest, state: 'running', files: g.files, queue: g.files.map(f => ({file: f.file, rel: re(f.rel), mode})),
        dirs: g.dirs.map(re), total: g.files.reduce((s, f) => s + f.file.size, 0), sent: 0, doneBytes: 0, done: 0,
        errors: [], xhrs: [], speed: 0, shown: false,
      };
      if (g.dir && !job.dirs.includes(label)) job.dirs.unshift(label);
      jobs.push(job);
      trRender(job);
      if (!job.queue.length) finish(job);
    }
    clearTimeout(hideT);
    pump();
  }

  window.addEventListener('beforeunload', e => {
    if (jobs.some(j => j.state === 'running')) { e.preventDefault(); e.returnValue = ''; }
  });

  const pickFiles = $('[data-pick-files]');
  const pickDir = $('[data-pick-dir]');
  pickFiles.addEventListener('change', () => {
    upload([...pickFiles.files].map(f => ({file: f, rel: f.name})), [], st.path);
    pickFiles.value = '';
  });
  pickDir.addEventListener('change', () => {
    upload([...pickDir.files].map(f => ({file: f, rel: f.webkitRelativePath || f.name})), [], st.path);
    pickDir.value = '';
  });

  // ------------------------------------------------------------------ drag and drop

  const ghost = $('[data-ghost]');
  const isExternal = dt => dt && [...dt.types].includes('Files') && !st.dragging;
  const folderAt = t => (t && t.closest ? t.closest('[data-drop-folder]') : null);
  const canMoveTo = to => st.dragging && st.dragging.every(p => to !== p && !to.startsWith(p + '/')) && st.dragging.some(p => parent(p) !== to);

  itemsEl.addEventListener('dragstart', e => {
    const it = e.target.closest('.fm-item');
    if (!it) return;
    if (!st.sel.has(it.dataset.name)) selectOnly(it.dataset.name);
    const list = selEntries();
    st.dragging = list.map(x => join(st.path, x.n));
    e.dataTransfer.effectAllowed = 'copyMove';
    e.dataTransfer.setData('application/x-lvs-files', JSON.stringify(st.dragging));
    e.dataTransfer.setData('text/plain', st.dragging.join('\n'));
    if (list.length === 1 && !list[0].d) {
      // Chromium: dropped on the desktop or a folder, the file is downloaded there
      e.dataTransfer.setData('DownloadURL', `application/octet-stream:${list[0].n}:${location.origin}${getUrl(st.dragging)}`);
    }
    $('.fm-ghost-ico', ghost).innerHTML = ICON[kind(list[0])] || ICON.file;
    $('[data-ghost-text]', ghost).textContent = list.length === 1 ? list[0].n : plural(list.length, T.items_1, T.items_n);
    ghost.classList.toggle('many', list.length > 1);
    e.dataTransfer.setDragImage(ghost, 18, 18);
    requestAnimationFrame(() => list.forEach(x => { const i = itemOf(x.n); if (i) i.classList.add('fm-dragging'); }));
  });
  document.addEventListener('dragend', () => {
    st.dragging = null;
    $$('.fm-dragging').forEach(i => i.classList.remove('fm-dragging'));
    clearTargets();
  });

  // open while files from the computer are over the page: entries and exits counted (dragover
  // is not sent while the pointer stays still in every browser, so no timer)
  let dragDepth = 0;
  function clearTargets() {
    $$('.fm-target').forEach(t => t.classList.remove('fm-target'));
  }
  function showDrop(title) {
    $('[data-drop-title]', dropEl).textContent = title;
    if (dropEl.hidden) { dropEl.hidden = false; requestAnimationFrame(() => dropEl.classList.add('on')); }
    else dropEl.classList.add('on');
  }
  function hideDrop() {
    dragDepth = 0;
    clearTargets();
    dropEl.classList.remove('on');
    setTimeout(() => { if (!dropEl.classList.contains('on')) dropEl.hidden = true; }, 200);
  }

  document.addEventListener('dragenter', e => {
    if (isExternal(e.dataTransfer)) dragDepth++;
  });
  document.addEventListener('dragleave', e => {
    if (!isExternal(e.dataTransfer)) return;
    if (--dragDepth <= 0) hideDrop();
  });
  document.addEventListener('dragend', () => hideDrop());
  window.addEventListener('blur', () => { if (!dropEl.hidden) hideDrop(); });

  document.addEventListener('dragover', e => {
    const external = isExternal(e.dataTransfer);
    if (!external && !st.dragging) return;
    const f = folderAt(e.target);
    const inMain = main.contains(e.target);
    clearTargets();
    if (st.dragging) {
      if (f && canMoveTo(f.dataset.dropFolder)) {
        e.preventDefault();
        e.dataTransfer.dropEffect = 'move';
        f.classList.add('fm-target');
      }
      return;
    }
    if (!f && !inMain) {
      e.preventDefault();
      e.dataTransfer.dropEffect = 'none';
      dropEl.classList.remove('on');                 // outside the file area: dimmed until it comes back
      return;
    }
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
    if (f) f.classList.add('fm-target');
    const to = f ? f.dataset.dropFolder : st.path;
    showDrop(fmt(T.drop_into, {name: to === '/' ? T.internal : baseName(to)}));
  });

  document.addEventListener('drop', async e => {
    const f = folderAt(e.target);
    if (st.dragging) {
      e.preventDefault();
      const paths = st.dragging;
      st.dragging = null;
      clearTargets();
      if (f && paths.every(p => f.dataset.dropFolder !== p)) move(paths, f.dataset.dropFolder);
      return;
    }
    if (!isExternal(e.dataTransfer)) return;
    e.preventDefault();
    hideDrop();
    if (!f && !main.contains(e.target)) return;
    const dest = f ? f.dataset.dropFolder : st.path;
    const entries = [...e.dataTransfer.items].filter(i => i.kind === 'file')
      .map(i => (i.webkitGetAsEntry ? i.webkitGetAsEntry() : null));
    const plain = [...e.dataTransfer.files];
    const out = {files: [], dirs: []};
    if (entries.length && entries.every(Boolean)) {
      for (const en of entries) await walk(en, '', out);
    } else plain.forEach(file => out.files.push({file, rel: file.name}));
    upload(out.files, out.dirs, dest);
  });

  async function walk(entry, prefix, out) {
    if (entry.isFile) {
      try {
        const file = await new Promise((res, rej) => entry.file(res, rej));
        out.files.push({file, rel: prefix + entry.name});
      } catch (e) { /* unreadable */ }
      return;
    }
    if (!entry.isDirectory) return;
    const dir = prefix + entry.name;
    out.dirs.push(dir);
    const reader = entry.createReader();
    for (;;) {
      const batch = await new Promise(res => reader.readEntries(res, () => res([])));
      if (!batch.length) break;
      for (const c of batch) await walk(c, dir + '/', out);
    }
  }

  // ------------------------------------------------------------------ toolbar and keyboard

  const actions = {
    back() { if (st.back.length) { st.fwd.push(st.path); load(st.back.pop(), 'back'); } },
    forward() { if (st.fwd.length) { st.back.push(st.path); load(st.fwd.pop(), 'fwd'); } },
    up() { if (st.path !== '/') go(parent(st.path), 'back'); },
    refresh() { load(st.path, 'same', {keep: true}); },
    retry() { load(st.path, 'same'); },
    mkdir, rename,
    upload() { pickFiles.click(); },
    'upload-dir'() { pickDir.click(); },
    download() { download(selPaths()); },
    move: askMove,
    delete: askDelete,
    clear() { selectOnly(null); },
    hidden() { st.hidden = !st.hidden; save('hidden', st.hidden ? '1' : '0'); render('same'); },
  };
  root.addEventListener('click', e => {
    const b = e.target.closest('[data-act]');
    if (b && actions[b.dataset.act] && !b.disabled) actions[b.dataset.act]();
    const s = e.target.closest('[data-sort]');
    if (s) {
      if (st.sortKey === s.dataset.sort) st.sortDir = -st.sortDir;
      else { st.sortKey = s.dataset.sort; st.sortDir = s.dataset.sort === 'name' ? 1 : -1; }
      save('sortKey', st.sortKey);
      save('sortDir', String(st.sortDir));
      render('same');
    }
    const v = e.target.closest('[data-view]');
    if (v && v.dataset.view !== st.view) { st.view = v.dataset.view; save('view', st.view); render('same'); }
    const p = e.target.closest('[data-place]');
    if (p) go(p.dataset.place);
  });
  let filterT = 0;
  $('[data-fm-filter]', root).addEventListener('input', e => {
    clearTimeout(filterT);
    filterT = setTimeout(() => { st.filter = e.target.value; render('none'); }, 120);
  });

  function columns() {
    const kids = itemsEl.children;
    if (st.view === 'list' || kids.length < 2) return 1;
    const top = kids[0].offsetTop;
    let n = 0;
    while (n < kids.length && kids[n].offsetTop === top) n++;
    return Math.max(1, n);
  }

  document.addEventListener('keydown', e => {
    if (document.querySelector('dialog[open]')) return;
    const typing = e.target.closest && e.target.closest('input, textarea, select, [contenteditable]');
    if (e.key === 'F5' && !e.ctrlKey) { e.preventDefault(); actions.refresh(); return; }
    if (typing) {
      if (e.key === 'Escape' && e.target.matches('[data-fm-filter]')) { e.target.value = ''; st.filter = ''; render('none'); view.focus(); }
      if (e.key === 'ArrowDown' && e.target.matches('[data-fm-filter]')) { view.focus(); moveFocus(0, false); e.preventDefault(); }
      return;
    }
    if (e.altKey && e.key === 'ArrowLeft') { e.preventDefault(); actions.back(); return; }
    if (e.altKey && e.key === 'ArrowRight') { e.preventDefault(); actions.forward(); return; }
    if ((e.altKey && e.key === 'ArrowUp') || e.key === 'Backspace') { e.preventDefault(); actions.up(); return; }
    if (e.key === '/' || ((e.ctrlKey || e.metaKey) && e.key === 'f')) { e.preventDefault(); $('[data-fm-filter]', root).focus(); return; }
    if (!root.contains(document.activeElement) && document.activeElement !== document.body) return;
    const names = st.shown.map(x => x.n);
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a') { e.preventDefault(); st.sel = new Set(names); updateSel(); return; }
    if (e.key === 'Escape') { selectOnly(null); return; }
    if (e.key === 'Delete') { askDelete(); return; }
    if (e.key === 'F2') { e.preventDefault(); rename(); return; }
    if (e.key === 'Enter') { const x = st.shown.find(v => v.n === st.focus) || selEntries()[0]; open(x); return; }
    if (e.key === ' ' && st.focus) {
      e.preventDefault();
      if (st.sel.has(st.focus)) st.sel.delete(st.focus); else st.sel.add(st.focus);
      updateSel();
      return;
    }
    const step = {ArrowRight: 1, ArrowLeft: -1, ArrowDown: columns(), ArrowUp: -columns(), Home: -1e9, End: 1e9}[e.key];
    if (step !== undefined && st.view === 'list' && (e.key === 'ArrowRight' || e.key === 'ArrowLeft')) return;
    if (step !== undefined) { e.preventDefault(); moveFocus(step, e.shiftKey); }
  });

  function moveFocus(step, extend) {
    const names = st.shown.map(x => x.n);
    if (!names.length) return;
    const at = names.indexOf(st.focus);
    const to = names[at < 0 ? 0 : Math.max(0, Math.min(names.length - 1, at + step))];
    if (extend) selectRange(to, false);
    else selectOnly(to);
    const it = itemOf(to);
    if (it) it.scrollIntoView({block: 'nearest'});
  }

  // ------------------------------------------------------------------ start

  let start = '/';
  try { if (location.hash.length > 1) start = decodeURI(location.hash.slice(1)); } catch (e) { /* ignore */ }
  if (root.dataset.online !== '1') showProblem(T.e_offline);
  else load(start, 'same');
  view.focus({preventScroll: true});
})();
