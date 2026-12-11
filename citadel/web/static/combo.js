// Custom drop-down lists. Every <select> (except [data-native]) becomes a field that opens a
// list in the top layer (popover), with a search box when there are many options (or with
// data-search). <input list="…" data-combo> gets the same list as suggestions, free text allowed.
// The native control stays in the form and receives the value, with input/change events, so
// forms, data-auto and data-st keep working. Options may carry data-hint (muted text on the right).
(() => {
  const SEARCH_FROM = 9;
  const norm = s => s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();
  let uid = 0;

  function options(ctl) {
    if (ctl.tagName === 'SELECT') {
      return [...ctl.options].map(o => ({value: o.value, label: o.textContent.trim(), hint: o.dataset.hint || '',
        disabled: o.disabled, group: o.parentElement.tagName === 'OPTGROUP' ? o.parentElement.label : ''}));
    }
    const dl = document.getElementById(ctl.dataset.list);
    return dl ? [...dl.options].map(o => ({value: o.value, label: o.label || o.value, hint: '', disabled: false, group: ''})) : [];
  }

  function enhance(ctl) {
    if (ctl.dataset.comboReady) return;
    ctl.dataset.comboReady = '1';
    const isSelect = ctl.tagName === 'SELECT';
    const id = 'combo-' + (++uid);
    const pop = document.createElement('div');
    pop.className = 'combo-pop';
    pop.id = id;
    pop.setAttribute('popover', 'auto');
    const search = document.createElement('input');
    search.className = 'combo-search';
    search.type = 'search';
    search.autocomplete = 'off';
    search.placeholder = (ctl.closest('[data-search-placeholder]') || document.body).dataset.searchPlaceholder || '…';
    const list = document.createElement('div');
    list.className = 'combo-list';
    list.setAttribute('role', 'listbox');
    const empty = document.createElement('p');
    empty.className = 'combo-empty';
    empty.textContent = document.body.dataset.noMatch || '—';
    pop.append(search, list, empty);
    document.body.append(pop);

    let field, active = -1, items = [];
    if (isSelect) {
      field = document.createElement('button');
      field.type = 'button';
      field.className = 'combo-field' + (ctl.classList.contains('grow') ? ' grow' : '');
      field.setAttribute('aria-haspopup', 'listbox');
      if (ctl.getAttribute('aria-label')) field.setAttribute('aria-label', ctl.getAttribute('aria-label'));
      field.innerHTML = '<span class="combo-value"></span><svg class="i combo-caret" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m7 10 5 5 5-5"/></svg>';
      ctl.classList.add('combo-native');
      ctl.tabIndex = -1;
      ctl.after(field);
    } else {
      field = ctl;
      ctl.dataset.list = ctl.getAttribute('list');
      ctl.removeAttribute('list');
      ctl.classList.add('combo-input');
      ctl.autocomplete = 'off';
    }
    const label = () => {
      if (!isSelect) return;
      const o = ctl.options[ctl.selectedIndex];
      field.querySelector('.combo-value').textContent = o ? (o.dataset.label || o.textContent.trim()) : '';
      field.disabled = ctl.disabled;
    };
    label();
    ctl.addEventListener('input', label);
    ctl.addEventListener('change', label);

    function place() {
      const r = field.getBoundingClientRect();
      const below = innerHeight - r.bottom, above = r.top;
      const h = Math.min(360, Math.max(below, above) - 16);
      pop.style.setProperty('--w', Math.max(r.width, 220) + 'px');
      pop.style.setProperty('--x', Math.min(r.left, innerWidth - Math.max(r.width, 220) - 8) + 'px');
      pop.style.setProperty('--h', h + 'px');
      if (below < 260 && above > below) {
        pop.style.setProperty('--y', 'auto'); pop.style.setProperty('--b', (innerHeight - r.top + 6) + 'px');
      } else {
        pop.style.setProperty('--y', (r.bottom + 6) + 'px'); pop.style.setProperty('--b', 'auto');
      }
    }

    function render() {
      const all = options(ctl);
      const q = norm(isSelect ? search.value : field.value);
      list.textContent = '';
      items = [];
      let lastGroup = null;
      all.forEach(o => {
        const hay = norm(o.label + ' ' + o.value + ' ' + o.hint);
        if (q && !hay.includes(q)) return;
        if (o.group && o.group !== lastGroup) {
          const g = document.createElement('div');
          g.className = 'combo-group'; g.textContent = o.group;
          list.append(g); lastGroup = o.group;
        }
        const el = document.createElement('div');
        el.className = 'combo-item';
        el.setAttribute('role', 'option');
        if (o.disabled) el.setAttribute('aria-disabled', 'true');
        const cur = isSelect ? ctl.value === o.value : field.value === o.value;
        if (cur) el.setAttribute('aria-selected', 'true');
        const text = document.createElement('span');
        text.className = 'combo-text';
        const at = q ? norm(o.label).indexOf(q) : -1;
        if (at >= 0) {
          const m = document.createElement('mark');
          m.textContent = o.label.slice(at, at + q.length);
          text.append(o.label.slice(0, at), m, o.label.slice(at + q.length));
        } else {
          text.textContent = o.label;
        }
        el.append(text);
        if (o.hint) { const h = document.createElement('span'); h.className = 'combo-hint'; h.textContent = o.hint; el.append(h); }
        if (cur) { el.insertAdjacentHTML('beforeend', '<svg class="i combo-check" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 12 5 5 9-10"/></svg>'); }
        el.addEventListener('pointerdown', ev => ev.preventDefault());
        el.addEventListener('click', () => { if (!o.disabled) choose(o.value); });
        el._o = o;
        list.append(el);
        items.push(el);
      });
      empty.hidden = items.length > 0;
      const sel = items.findIndex(el => el.getAttribute('aria-selected'));
      setActive(sel >= 0 ? sel : (q ? 0 : -1), true);
    }

    function setActive(i, center) {
      items.forEach(el => el.classList.remove('active'));
      active = Math.max(-1, Math.min(i, items.length - 1));
      if (active >= 0) {
        items[active].classList.add('active');
        items[active].scrollIntoView({block: center ? 'center' : 'nearest'});
      }
    }

    function choose(v) {
      if (isSelect) {
        if (ctl.value !== v) {
          ctl.value = v;
          ctl.dispatchEvent(new Event('input', {bubbles: true}));
          ctl.dispatchEvent(new Event('change', {bubbles: true}));
        }
        label();
        pop.hidePopover();
        field.focus();
      } else {
        field.value = v;
        field.dispatchEvent(new Event('input', {bubbles: true}));
        pop.hidePopover();
      }
    }

    function show() {
      if (pop.matches(':popover-open')) return;
      const many = options(ctl).length >= SEARCH_FROM || ctl.dataset.search !== undefined;
      search.hidden = !isSelect || !many;
      search.value = '';
      place();
      pop.showPopover();
      render();
      if (!search.hidden) search.focus();
    }

    function keys(e) {
      if (!pop.matches(':popover-open')) {
        if (['ArrowDown', 'ArrowUp'].includes(e.key) || (isSelect && (e.key === 'Enter' || e.key === ' '))) { e.preventDefault(); show(); }
        return;
      }
      if (e.key === 'ArrowDown') { e.preventDefault(); setActive(active + 1); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(active - 1); }
      else if (e.key === 'Enter') {
        if (active >= 0 && !items[active]._o.disabled) { e.preventDefault(); choose(items[active]._o.value); }
      } else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); pop.hidePopover(); field.focus(); }
      else if (e.key === 'Tab') pop.hidePopover();
    }

    if (isSelect) {
      field.addEventListener('click', () => pop.matches(':popover-open') ? pop.hidePopover() : show());
      field.addEventListener('keydown', keys);
      search.addEventListener('keydown', keys);
      search.addEventListener('input', render);
    } else {
      field.addEventListener('focus', show);
      field.addEventListener('click', show);
      field.addEventListener('keydown', keys);
      field.addEventListener('input', () => { if (!pop.matches(':popover-open')) show(); else render(); });
    }
    pop.addEventListener('toggle', e => field.classList.toggle('open', e.newState === 'open'));
    addEventListener('resize', () => { if (pop.matches(':popover-open')) place(); });
    document.addEventListener('scroll', e => {
      if (pop.matches(':popover-open') && !pop.contains(e.target)) place();
    }, true);
  }

  function scan(root) {
    root.querySelectorAll('select:not([data-native]), input[list][data-combo]').forEach(enhance);
  }
  if (HTMLElement.prototype.showPopover) {
    scan(document);
    document.addEventListener('lvs:part', e => scan(e.detail));
  }
})();
