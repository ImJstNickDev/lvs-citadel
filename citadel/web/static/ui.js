// Small UI behaviours: tabs, the mobile menu, range values, quick filters.
document.documentElement.classList.add('js');

// Tabs: <nav class="tabs" data-tabs><a href="#name" data-tab="name">…</a></nav> and
// <section class="tabpanel" data-panel="name">. The URL hash selects the tab; a hash naming an
// element inside a panel opens that panel and scrolls to it (form redirects use anchors such
// as #maintenance).
(() => {
  const nav = document.querySelector('.tabs[data-tabs]');
  if (!nav) return;
  const links = [...nav.querySelectorAll('a[data-tab]')];
  const panels = [...document.querySelectorAll('.tabpanel[data-panel]')];
  const key = 'citadel-tab:' + location.pathname;
  function show(name, scrollTo) {
    if (!panels.some(p => p.dataset.panel === name)) name = links[0].dataset.tab;
    links.forEach(a => a.setAttribute('aria-selected', a.dataset.tab === name ? 'true' : 'false'));
    panels.forEach(p => p.classList.toggle('active', p.dataset.panel === name));
    try { sessionStorage.setItem(key, name); } catch (e) { /* private mode */ }
    if (scrollTo) requestAnimationFrame(() => scrollTo.scrollIntoView({block: 'start'}));
    document.dispatchEvent(new CustomEvent('tab', {detail: name}));
  }
  function saved() {
    try { return sessionStorage.getItem(key) || links[0].dataset.tab; } catch (e) { return links[0].dataset.tab; }
  }
  function fromHash() {
    const h = decodeURIComponent(location.hash.slice(1));
    if (!h) return show(saved());
    if (panels.some(p => p.dataset.panel === h)) return show(h);
    const el = document.getElementById(h);
    if (el && el.tagName === 'DIALOG') {               // #dlg-… opens that dialog
      show(saved());
      return window.lvsDialog && window.lvsDialog.open(el);
    }
    const panel = el && el.closest('.tabpanel[data-panel]');
    show(panel ? panel.dataset.panel : links[0].dataset.tab, el);
    if (el) {                                          // where a form sent us back: a short glow
      el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash');
    }
  }
  links.forEach(a => a.addEventListener('click', e => {
    e.preventDefault();
    history.replaceState(null, '', '#' + a.dataset.tab);
    show(a.dataset.tab);
  }));
  nav.setAttribute('role', 'tablist');
  links.forEach(a => a.setAttribute('role', 'tab'));
  window.addEventListener('hashchange', fromHash);
  fromHash();
})();

// Mobile menu
(() => {
  const btn = document.querySelector('.nav-toggle');
  const side = document.getElementById('side');
  if (!btn || !side) return;
  btn.addEventListener('click', () => {
    const open = side.classList.toggle('open');
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  });
  document.addEventListener('click', e => {
    if (side.classList.contains('open') && !side.contains(e.target) && !btn.contains(e.target)) {
      side.classList.remove('open');
      btn.setAttribute('aria-expanded', 'false');
    }
  });
})();

// <input type=range> with an <output> next to it
document.querySelectorAll('.range-row').forEach(row => {
  const input = row.querySelector('input[type=range]');
  const out = row.querySelector('output');
  if (!input || !out) return;
  const upd = () => {
    out.textContent = input.value + (row.dataset.unit || '');
    const p = (input.value - (input.min || 0)) * 100 / ((input.max || 100) - (input.min || 0));
    input.style.setProperty('--p', p + '%');
  };
  input.addEventListener('input', upd);
  upd();
});

// Quick filter: <input data-filter="#target"> hides the [data-item] elements of the target
// whose text does not match.
document.querySelectorAll('input[data-filter]').forEach(input => {
  const target = document.querySelector(input.dataset.filter);
  if (!target) return;
  input.addEventListener('input', () => {
    const q = input.value.trim().toLowerCase();
    let shown = 0;
    target.querySelectorAll('[data-item]').forEach(el => {
      const ok = !q || el.textContent.toLowerCase().includes(q);
      el.hidden = !ok;
      if (ok) shown++;
    });
    const none = document.querySelector(input.dataset.filter + '-empty');
    if (none) none.hidden = shown > 0;
  });
});

// Keyboard: "/" focuses the page's search field
document.addEventListener('keydown', e => {
  if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
  const tag = (document.activeElement && document.activeElement.tagName) || '';
  if (/INPUT|TEXTAREA|SELECT/.test(tag)) return;
  const s = document.querySelector('[data-search]');
  if (s) { e.preventDefault(); s.focus(); }
});

// <a data-goto="tab"> switches tab even when the hash is already that tab
document.addEventListener('click', e => {
  const a = e.target.closest('[data-goto]');
  if (!a) return;
  e.preventDefault();
  history.replaceState(null, '', '#');
  location.hash = a.dataset.goto;
  window.scrollTo({top: 0, behavior: 'smooth'});
});

// Segmented panes: <div class="seg" data-panes="x"><button data-pane="a">…</div> shows the
// element with data-pane-of="x" data-pane-name="a" and hides its siblings.
document.addEventListener('click', e => {
  const b = e.target.closest('[data-panes] [data-pane]');
  if (!b) return;
  const group = b.closest('[data-panes]');
  const name = group.dataset.panes;
  group.querySelectorAll('[data-pane]').forEach(x => x.setAttribute('aria-selected', x === b ? 'true' : 'false'));
  document.querySelectorAll(`[data-pane-of="${name}"]`).forEach(p => {
    const on = p.dataset.paneName === b.dataset.pane;
    p.hidden = !on;
    if (on) { p.classList.remove('pane-in'); void p.offsetWidth; p.classList.add('pane-in'); }
  });
});

// Copy buttons: data-copy="#element" copies its text; the button says "Copied" for a moment.
document.addEventListener('click', async e => {
  const b = e.target.closest('[data-copy]');
  if (!b) return;
  const el = document.querySelector(b.dataset.copy);
  if (!el) return;
  try {
    await navigator.clipboard.writeText(el.textContent.trim());
  } catch (err) {
    const r = document.createRange(); r.selectNodeContents(el);
    const s = getSelection(); s.removeAllRanges(); s.addRange(r);
    document.execCommand && document.execCommand('copy');
  }
  b.classList.add('done');
  setTimeout(() => b.classList.remove('done'), 1400);
});

// Show / hide a password: <span class="pw"><input type=password><button data-reveal>
document.addEventListener('click', e => {
  const b = e.target.closest('[data-reveal]');
  if (!b) return;
  const i = b.parentElement.querySelector('input');
  i.type = i.type === 'password' ? 'text' : 'password';
  b.classList.toggle('on', i.type === 'text');
});

// form[data-dirty]: the save button appears only once the value differs from the saved one
document.querySelectorAll('form[data-dirty]').forEach(f => {
  const i = f.querySelector('input:not([type=hidden])');
  const start = i.value;
  const upd = () => f.classList.toggle('dirty', i.value.trim() !== start && i.value.trim() !== '');
  i.addEventListener('input', upd);
  i.addEventListener('keydown', e => { if (e.key === 'Escape') { i.value = start; upd(); i.blur(); } });
});

// textarea[data-count]: live character count ([data-count-of=id]) and preview ([data-preview-of=id])
document.querySelectorAll('textarea[data-count]').forEach(t => {
  const count = document.querySelector(`[data-count-of="${t.id}"]`);
  const prev = document.querySelector(`[data-preview-of="${t.id}"]`);
  const upd = () => {
    if (count) count.textContent = t.value.length;
    if (prev) { prev.textContent = t.value || prev.dataset.empty; prev.classList.toggle('empty', !t.value); }
  };
  t.addEventListener('input', upd);
  upd();
});


// Forms marked data-auto apply as soon as the control changes (slider released, option
// picked), without leaving the page; their button is only the no-JavaScript fallback.
document.querySelectorAll('form[data-auto]').forEach(form => {
  const ctl = form.querySelector('input[type=range], select');
  if (!ctl) return;
  const row = ctl.closest('.range-row');
  ctl.addEventListener('input', () => { ctl.dataset.touched = Date.now(); });
  ctl.addEventListener('change', async () => {
    ctl.dataset.touched = Date.now();
    row && row.classList.add('sending');
    try {
      const r = await fetch(form.action, {method: 'POST', body: new FormData(form), credentials: 'same-origin'});
      row && row.classList.toggle('failed', !r.ok);
    } catch (e) {
      row && row.classList.add('failed');
    }
    row && row.classList.remove('sending');
  });
});

// Controls marked data-st="name" follow the tablet's status (data-name on [data-tablet] of the
// live status strip), unless someone moved them in the last 20 seconds.
function followTablet(root) {
  const t = (root || document).querySelector('[data-tablet]');
  if (!t) return;
  document.querySelectorAll('[data-st]').forEach(ctl => {
    const v = t.dataset[ctl.dataset.st];     // data-screen_timeout → dataset.screen_timeout
    if (v === undefined || Date.now() - (+ctl.dataset.touched || 0) < 20000 || ctl.value === v) return;
    if (ctl.tagName === 'SELECT' && ![...ctl.options].some(o => o.value === v)) {
      const o = new Option(+v >= 86400 ? (ctl.dataset.never || '∞') : (+v >= 60 ? Math.round(v / 60) + ' min' : v + ' s'), v);
      o.disabled = true;
      ctl.add(o, 0);
    }
    ctl.value = v;
    ctl.dispatchEvent(new Event('input'));
    delete ctl.dataset.touched;
  });
}
document.addEventListener('lvs:part', e => followTablet(e.detail));

// App catalogue: older versions of a package stay hidden until asked for.
document.querySelectorAll('button[data-older]').forEach(b => b.addEventListener('click', () => {
  const g = b.closest('tbody');
  g.classList.toggle('show-older');
}));

// select[data-submit]: picking a value sends its form (filters)
document.addEventListener('change', e => {
  if (e.target.matches && e.target.matches('select[data-submit]') && e.target.form) e.target.form.requestSubmit();
});

// Long submits (a backup, a test restore): the button says what is happening and is not pressed twice.
document.addEventListener('submit', e => {
  const f = e.target.closest('form[data-busy]');
  if (!f || e.defaultPrevented) return;
  f.classList.add('busy');
  setTimeout(() => f.querySelectorAll('button[type=submit]').forEach(b => { b.disabled = true; }), 0);
});

// A file field shown as a drop area: <label class="drop"><span data-drop-label><input type=file>
document.addEventListener('change', e => {
  const i = e.target.closest('label.drop input[type=file]');
  if (!i) return;
  const l = i.closest('label.drop');
  l.classList.toggle('has-file', i.files.length > 0);
  if (i.files.length) l.querySelector('[data-drop-label]').textContent = `${i.files[0].name} · ${(i.files[0].size / 1048576).toFixed(1)} MB`;
});

// New passphrase: strength bars (length and variety) and the two fields must match.
document.querySelectorAll('form[data-pass-form]').forEach(f => {
  const [a, b] = f.querySelectorAll('input[type=password]');
  const out = f.querySelector('[data-pass-check]'), bars = f.querySelector('[data-strength]');
  const btn = f.querySelector('button[type=submit]'), min = +out.dataset.min;
  const check = () => {
    const v = a.value;
    const kinds = [/[a-z]/, /[A-Z]/, /\d/, /[^\w]|_/].filter(r => r.test(v)).length;
    const score = !v ? 0 : v.length < min ? 1 : Math.min(4, 1 + (v.length >= 16) + (v.length >= 24) + (kinds >= 3));
    bars.dataset.score = score;
    let msg = ' ', cls = '';
    if (v && v.length < min) { msg = out.dataset.short; cls = 'warn-text'; }
    else if (v && b.value && v !== b.value) { msg = out.dataset.mismatch; cls = 'danger-text'; }
    else if (v && v === b.value) { msg = out.dataset.ok; cls = 'ok-text'; }
    out.textContent = msg;
    out.className = 'pin-check small ' + cls;
    btn.disabled = !(v.length >= min && v === b.value);
  };
  [a, b].forEach(i => i.addEventListener('input', check));
});
