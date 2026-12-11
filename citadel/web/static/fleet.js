// The Tablets page (devices/list.html): filter by text and labels, select tablets (their box,
// or a click on a card once something is selected; Shift for a range, Esc to clear), then put
// labels on them or send them an action. The selection survives the page reloads after
// changing labels (sessionStorage).
// progress bars: each segment as wide as its count (no inline styles: CSP)
document.querySelectorAll('.batch-bar [data-flex]').forEach(s => { s.style.flex = s.dataset.flex; s.hidden = s.dataset.flex === '0'; });

(() => {
  const grid = document.getElementById('tablets');
  if (!grid) return;
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const fmt = (s, o) => String(s || '').replace(/\{(\w+)\}/g, (_, k) => (o[k] ?? ''));
  const cards = $$('.tablet-pick', grid);
  const bar = $('[data-sel-bar]');
  const KEY = 'fleet.sel';

  let sel = new Set();
  try { sel = new Set(JSON.parse(sessionStorage.getItem(KEY) || '[]')); } catch (e) { /* none */ }
  const known = new Set(cards.map(c => c.dataset.number));
  sel = new Set([...sel].filter(n => known.has(n)));
  let anchor = null;

  const save = () => { try { sessionStorage.setItem(KEY, JSON.stringify([...sel])); } catch (e) { /* private */ } };
  const visible = () => cards.filter(c => !c.hidden);

  function update() {
    cards.forEach(c => {
      const on = sel.has(c.dataset.number);
      c.classList.toggle('selected', on);
      $('[data-pick]', c).setAttribute('aria-pressed', String(on));
    });
    const n = sel.size;
    document.body.classList.toggle('fleet-selecting', n > 0);
    bar.classList.toggle('open', n > 0);
    $('[data-sel-n]', bar).textContent = n;
    const txt = $('[data-sel-text]', bar);
    txt.textContent = n === 1 ? txt.dataset.one : txt.dataset.many;
    const off = cards.filter(c => sel.has(c.dataset.number) && c.dataset.online !== '1').length;
    const o = $('[data-sel-offline]', bar);
    o.textContent = off ? fmt(o.dataset.tpl, {n: off}) : '';
    const vis = visible();
    const all = vis.length && vis.every(c => sel.has(c.dataset.number));
    const l = $('[data-sv-label]');
    if (l) l.textContent = all ? l.dataset.none : l.dataset.all;
    save();
  }

  function toggle(card, on) {
    const n = card.dataset.number;
    if (on ?? !sel.has(n)) sel.add(n); else sel.delete(n);
    anchor = card;
  }

  function range(to) {
    const vis = visible();
    const a = vis.indexOf(anchor), b = vis.indexOf(to);
    if (a < 0) { toggle(to, true); return; }
    vis.slice(Math.min(a, b), Math.max(a, b) + 1).forEach(c => sel.add(c.dataset.number));
  }

  grid.addEventListener('click', e => {
    const card = e.target.closest('.tablet-pick');
    if (!card) return;
    const box = e.target.closest('[data-pick]');
    const picking = box || sel.size > 0 || e.ctrlKey || e.metaKey || e.shiftKey;
    if (!picking) return;                          // nothing selected: the card opens the tablet
    e.preventDefault();
    if (e.shiftKey && anchor) range(card); else toggle(card);
    update();
  });

  $('[data-select-visible]').addEventListener('click', () => {
    const vis = visible();
    const all = vis.every(c => sel.has(c.dataset.number));
    vis.forEach(c => (all ? sel.delete(c.dataset.number) : sel.add(c.dataset.number)));
    update();
  });
  $('[data-sel-clear]', bar).addEventListener('click', () => { sel.clear(); update(); });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && sel.size && !document.querySelector('dialog[open]')) { sel.clear(); update(); }
  });

  // ---- filters: text and labels (any of the chosen ones)
  const search = $('[data-fleet-search]');
  const chips = $$('[data-tag-filter]');
  const want = new Set();
  function filter() {
    const q = (search ? search.value : '').trim().toLowerCase();
    let shown = 0;
    cards.forEach(c => {
      const tags = c.dataset.tags ? c.dataset.tags.split(',') : [];
      const ok = (!q || c.textContent.toLowerCase().includes(q)) && (!want.size || tags.some(t => want.has(t)));
      if (ok && c.hidden) {
        c.classList.remove('fleet-in'); void c.offsetWidth; c.classList.add('fleet-in');
        c.style.setProperty('--i', Math.min(shown, 20));
      }
      c.hidden = !ok;
      if (ok) shown++;
    });
    $('#tablets-empty').hidden = shown > 0;
    chips.forEach(ch => {
      const id = ch.dataset.tagFilter;
      const on = id ? want.has(id) : !want.size;
      ch.classList.toggle('active', on);
      if (id) ch.setAttribute('aria-pressed', String(on));
    });
    update();
  }
  chips.forEach(ch => ch.addEventListener('click', () => {
    const id = ch.dataset.tagFilter;
    if (!id) want.clear(); else if (want.has(id)) want.delete(id); else want.add(id);
    filter();
  }));
  if (search) search.addEventListener('input', filter);

  // ---- the selected tablets go with the forms
  function carry(form) {
    $$('input[name=n]', form).forEach(i => i.remove());
    sel.forEach(n => {
      const i = document.createElement('input');
      i.type = 'hidden'; i.name = 'n'; i.value = n;
      form.append(i);
    });
  }

  const act = document.getElementById('dlg-fleet');
  const reach = () => {
    const n = sel.size;
    const off = cards.filter(c => sel.has(c.dataset.number) && c.dataset.online !== '1').length;
    $$('[data-reach]', act).forEach(p => {
      p.textContent = fmt(act.dataset.reachTpl, {n}) + (off ? ' ' + fmt(act.dataset.reachOffTpl, {n: off}) : '');
    });
    $('.dlg-titles p', $('[data-step=main]', act)).textContent = fmt(act.dataset.reachTpl, {n});
  };
  $$('[data-dialog=dlg-fleet]').forEach(b => b.addEventListener('click', reach));
  $$('[data-fleet-form]', act).forEach(f => f.addEventListener('submit', () => {
    carry(f);
    f.querySelectorAll('button[type=submit]').forEach(b => { b.disabled = true; b.classList.add('busy'); });
  }));

  // ---- labels on the selection: each one on all / some / none of the selected tablets
  const tagsDlg = document.getElementById('dlg-fleet-tags');
  const picks = $$('[data-tag]', tagsDlg);
  const state = (p, st) => {
    p.dataset.state = st;
    p.setAttribute('aria-pressed', st === 'all' ? 'true' : st === 'some' ? 'mixed' : 'false');
  };
  const openTags = () => {
    const chosen = cards.filter(c => sel.has(c.dataset.number));
    const sub = $('[data-tags-sub]', tagsDlg);
    sub.textContent = fmt(sub.dataset.tpl, {n: chosen.length});
    picks.forEach(p => {
      const have = chosen.filter(c => (c.dataset.tags || '').split(',').includes(p.dataset.tag)).length;
      const st = have === 0 ? 'none' : have === chosen.length ? 'all' : 'some';
      p.dataset.start = st;
      state(p, st);
      $('[data-hint]', p).textContent = st === 'some' ? `${have}/${chosen.length}` : '';
    });
    const ns = $('[data-new-sub]', tagsDlg);
    ns.textContent = fmt(ns.dataset.tpl, {n: chosen.length});
    $('[data-tag-new] input[name=apply]', tagsDlg).value = [...sel].join(',');
  };
  $$('[data-dialog=dlg-fleet-tags]').forEach(b => b.addEventListener('click', openTags));
  picks.forEach(p => p.addEventListener('click', () => {
    const order = p.dataset.start === 'some' ? ['some', 'all', 'none'] : ['none', 'all'];
    state(p, order[(order.indexOf(p.dataset.state) + 1) % order.length]);
    p.classList.remove('pop'); void p.offsetWidth; p.classList.add('pop');
  }));
  const tagForm = $('[data-fleet-tags]', tagsDlg);
  if (tagForm) tagForm.addEventListener('submit', () => {
    carry(tagForm);
    $$('input[name=add], input[name=remove]', tagForm).forEach(i => i.remove());
    picks.forEach(p => {
      const name = p.dataset.state === 'all' && p.dataset.start !== 'all' ? 'add'
        : p.dataset.state === 'none' && p.dataset.start !== 'none' ? 'remove' : null;
      if (!name) return;
      const i = document.createElement('input');
      i.type = 'hidden'; i.name = name; i.value = p.dataset.tag;
      tagForm.append(i);
    });
  });

  // ---- a new label: live preview
  const newForm = $('[data-tag-new]', tagsDlg);
  const preview = $('[data-tag-preview]', newForm);
  const paint = () => {
    const name = $('[data-tag-name]', newForm).value.trim();
    preview.textContent = name || preview.dataset.empty;
    const c = $('input[name=color]:checked', newForm);
    preview.className = 'tag c-' + (c ? c.value : 'gray');
  };
  newForm.addEventListener('input', paint);
  newForm.addEventListener('change', paint);

  const fromHash = /^#tag-(\d+)$/.exec(location.hash);
  if (fromHash && chips.some(ch => ch.dataset.tagFilter === fromHash[1])) want.add(fromHash[1]);
  filter();
})();

// The page that follows one action (devices/action.html): polls its state until every tablet
// has answered (or was skipped). Offline tablets stay "waiting" until they come back.
(() => {
  const box = document.getElementById('batch');
  if (!box) return;
  const d = box.dataset;
  const fmt = (s, o) => String(s || '').replace(/\{(\w+)\}/g, (_, k) => (o[k] ?? ''));
  const rows = new Map([...box.querySelectorAll('[data-n]')].map(li => [li.dataset.n, li]));
  const tt = k => d['t' + k.charAt(0).toUpperCase() + k.slice(1)] || k;
  const skipText = k => d['tSkip' + k.split('_').map(w => w.charAt(0).toUpperCase() + w.slice(1)).join('')] || k;
  let delay = 2000;
  const clock = (el, at) => {
    el.dataset.biAt = at || '';
    el.textContent = at ? new Date(at * 1000).toLocaleTimeString(document.documentElement.lang || [], {hour: '2-digit', minute: '2-digit', second: '2-digit'}) : '';
  };
  box.querySelectorAll('[data-bi-at]').forEach(el => clock(el, +el.dataset.biAt));

  function paint(p) {
    box.querySelector('[data-b-progress]').textContent = fmt(d.tProgress, {done: p.counts.done, total: p.total});
    for (const [k, n] of Object.entries(p.counts)) {
      const seg = box.querySelector(`[data-seg=${k}]`);
      if (seg) { seg.style.flex = n; seg.hidden = !n; }
      const c = box.querySelector(`[data-count=${k}]`);
      if (c) { c.querySelector('strong').textContent = n; if (n) c.hidden = false; }
    }
    p.items.forEach(it => {
      const li = rows.get(String(it.number));
      if (!li) return;
      const was = [...li.classList].find(c => c.startsWith('st-'));
      if (was !== 'st-' + it.state) {
        li.classList.remove(was);
        li.classList.add('st-' + it.state, 'changed');
        setTimeout(() => li.classList.remove('changed'), 900);
      }
      li.querySelector('[data-bi-state]').textContent = tt(it.state);
      const det = li.querySelector('[data-bi-detail]');
      det.textContent = it.state === 'skipped' ? skipText(it.detail) : (it.detail || '').slice(0, 80);
      det.title = it.detail || '';
      li.querySelector('[data-bi-dot]').classList.toggle('live', it.online);
      clock(li.querySelector('[data-bi-at]'), it.at);
      li.querySelector('[data-bi-online]').textContent = it.online ? d.tOnline : d.tOffline;
    });
    const over = p.finished === p.total;
    box.querySelector('[data-b-live]').hidden = over;
    box.querySelector('[data-b-note]').hidden = !p.counts.waiting;
    return over;
  }

  async function tick() {
    if (document.hidden) { setTimeout(tick, delay); return; }
    try {
      const r = await fetch(d.stateUrl, {credentials: 'same-origin', headers: {Accept: 'application/json'}});
      if (r.ok && paint(await r.json())) return;
    } catch (e) { /* try again */ }
    delay = Math.min(delay * 1.25, 10000);
    setTimeout(tick, delay);
  }
  if (d.finished !== '1') setTimeout(tick, delay);
})();
