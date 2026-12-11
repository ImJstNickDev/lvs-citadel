// Global search (Ctrl+K / ⌘K, or the button in the sidebar): tablets, labels, apps, users,
// pages and actions from /search, as the user types. Arrows move, Enter opens, Ctrl/⌘+Enter
// opens in a new tab. Places opened from here come back first next time (localStorage).
(() => {
  const dlg = document.getElementById('palette');
  if (!dlg) return;
  const input = dlg.querySelector('input');
  const list = dlg.querySelector('.palette-list');
  const mac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
  if (mac) document.querySelectorAll('[data-mod-key]').forEach(k => { k.textContent = k.textContent.replace('Ctrl', '⌘'); });
  const KEY = 'palette.recent';
  let items = [], active = 0, seq = 0, timer = null;

  const iconOf = name => {
    const tpl = dlg.querySelector(`template[data-icon="${name}"]`) || dlg.querySelector('template[data-icon="next"]');
    return tpl.content.cloneNode(true);
  };
  const recent = () => { try { return JSON.parse(localStorage.getItem(KEY) || '[]'); } catch (e) { return []; } };
  const remember = it => {
    const r = [{title: it.title, label: it.label || '', url: it.url, icon: it.icon},
      ...recent().filter(x => x.url !== it.url)].slice(0, 5);
    try { localStorage.setItem(KEY, JSON.stringify(r)); } catch (e) { /* private mode */ }
  };

  // the words typed, highlighted in a text (no HTML from the server is ever inserted)
  function marked(text, q) {
    const frag = document.createDocumentFragment();
    const words = q.toLowerCase().split(/\s+/).filter(Boolean);
    const low = text.toLowerCase();
    const hits = [];
    words.forEach(w => { let i = low.indexOf(w); while (i >= 0) { hits.push([i, i + w.length]); i = low.indexOf(w, i + w.length); } });
    hits.sort((a, b) => a[0] - b[0]);
    let at = 0;
    hits.forEach(([a, b]) => {
      if (a < at) return;
      frag.append(text.slice(at, a));
      const m = document.createElement('mark');
      m.textContent = text.slice(a, b);
      frag.append(m);
      at = b;
    });
    frag.append(text.slice(at));
    return frag;
  }

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function render(groups, q) {
    list.replaceChildren();
    items = [];
    groups.forEach(g => {
      if (!g.items.length) return;
      const sec = el('div', 'palette-group');
      sec.setAttribute('role', 'group');
      sec.setAttribute('aria-label', g.title);
      sec.append(el('p', 'palette-h', g.title));
      g.items.forEach(it => {
        const a = el('a', 'palette-item');
        a.href = it.url;
        a.setAttribute('role', 'option');
        a.id = 'pi-' + items.length;
        a.dataset.i = items.length;
        a.style.setProperty('--d', Math.min(items.length, 12) * 14 + 'ms');
        const ic = el('span', 'pi-ico' + (it.color ? ' c-' + it.color : '') + (it.state ? ' st-' + it.state : ''));
        ic.append(iconOf(it.icon));
        const txt = el('span', 'pi-text');
        const title = el('strong');
        title.append(marked(it.title, q));
        if (it.label) { const l = el('span', 'pi-label'); l.append(marked(it.label, q)); title.append(l); }
        txt.append(title);
        if (it.sub) { const s = el('small'); s.append(marked(it.sub, q)); txt.append(s); }
        a.append(ic, txt);
        if (it.badge) a.append(el('span', 'pi-badge st-' + (it.state || ''), it.badge));
        const goIco = el('span', 'pi-go');
        goIco.append(iconOf('next'));
        a.append(goIco);
        sec.append(a);
        items.push({el: a, it});
      });
      list.append(sec);
    });
    if (!items.length) list.append(el('p', 'palette-empty', dlg.dataset.tNone));
    select(0, false);
  }

  function select(i, scroll = true) {
    if (!items.length) { input.removeAttribute('aria-activedescendant'); return; }
    active = (i + items.length) % items.length;
    items.forEach((x, n) => x.el.classList.toggle('on', n === active));
    input.setAttribute('aria-activedescendant', items[active].el.id);
    if (scroll) items[active].el.scrollIntoView({block: 'nearest'});
  }

  async function query() {
    const q = input.value.trim();
    const mine = ++seq;
    dlg.classList.add('loading');
    try {
      const r = await fetch(dlg.dataset.url + '?q=' + encodeURIComponent(q),
        {credentials: 'same-origin', headers: {Accept: 'application/json'}});
      if (r.redirected || !r.ok) throw new Error(String(r.status));
      const data = await r.json();
      if (mine !== seq) return;
      const groups = data.groups;
      if (!q && recent().length) groups.unshift({key: 'recent', title: dlg.dataset.tRecent, items: recent()});
      render(groups, q);
    } catch (e) {
      if (mine !== seq) return;
      items = [];
      list.replaceChildren(el('p', 'palette-empty', dlg.dataset.tError));
    } finally {
      if (mine === seq) dlg.classList.remove('loading');
    }
  }

  function open() {
    if (dlg.open) { input.select(); return; }
    input.value = '';
    if (window.lvsDialog) window.lvsDialog.open(dlg); else dlg.showModal();
    setTimeout(() => input.focus(), 20);
    query();
  }

  function go(i, newTab) {
    const x = items[i];
    if (!x) return;
    remember(x.it);
    if (newTab) { window.open(x.it.url, '_blank', 'noopener'); return; }
    const here = location.pathname + location.search;
    const [path, hash] = x.it.url.split('#');
    location.href = x.it.url;
    if (hash && path === here) dlg.close();        // same page, another place: no reload
  }

  input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(query, 110); });
  input.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown') { e.preventDefault(); select(active + 1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); select(active - 1); }
    else if (e.key === 'Enter') { e.preventDefault(); go(active, e.ctrlKey || e.metaKey); }
  });
  list.addEventListener('mousemove', e => {
    const a = e.target.closest('.palette-item');
    if (a && +a.dataset.i !== active) select(+a.dataset.i, false);
  });
  list.addEventListener('click', e => {
    const a = e.target.closest('.palette-item');
    if (!a) return;
    if (e.ctrlKey || e.metaKey) { remember(items[+a.dataset.i].it); return; }
    e.preventDefault();
    go(+a.dataset.i, false);
  });
  document.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'k') { e.preventDefault(); open(); }
  });
  document.querySelectorAll('[data-palette-open]').forEach(b => b.addEventListener('click', open));
})();
