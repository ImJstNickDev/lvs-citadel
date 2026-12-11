// License page only: the app sheet (one dialog filled from the clicked row) and the PIN check.
// Called by templates/licenses/detail.html; reads the data-* attributes of .app-row buttons
// (p package, l label, n version name, v version code, s system, e enabled, b uninstall blocked).
(() => {
  const dlg = document.getElementById('dlg-app');
  if (dlg) {
    const q = s => dlg.querySelector(s);
    document.addEventListener('click', e => {
      const row = e.target.closest('.app-row[data-app]');
      if (!row) return;
      const d = row.dataset;
      const sys = d.s === '1', on = d.e === '1', blocked = d.b === '1';
      q('[data-app-ico]').textContent = (d.l || d.p).slice(0, 1).toUpperCase();
      q('[data-app-name]').textContent = d.l;
      q('[data-app-pkg]').textContent = d.p;
      q('[data-app-ver]').textContent = `${d.n || '—'} (${d.v})`;
      q('[data-app-tags]').replaceChildren(...[...row.querySelectorAll('.app-tags .badge')].map(b => b.cloneNode(true)));
      const show = {
        app_open: on, app_stop: true, app_disable: on, app_enable: !on,
        app_block_uninstall: !sys && !blocked, app_allow_uninstall: !sys && blocked, app_uninstall: !sys,
        app_permission: !sys,
      };
      dlg.querySelectorAll('form[data-app-act]').forEach(f => {
        f.hidden = !show[f.dataset.appAct];
        f.querySelector('input[name=package]').value = d.p;
        if (f.dataset.confirmTpl) f.dataset.confirm = f.dataset.confirmTpl.replace('{p}', d.p);
      });
      window.lvsDialog.open(dlg, row);
    });
  }

  // PIN: the save button wakes up only when both fields hold the same 6–12 digits
  document.querySelectorAll('form[data-pin-form]').forEach(f => {
    const a = f.querySelector('#pin1'), b = f.querySelector('#pin2');
    const out = f.querySelector('[data-pin-check]'), btn = f.querySelector('button[type=submit]');
    const check = () => {
      const okA = /^[0-9]{6,12}$/.test(a.value);
      let msg = ' ', cls = '';
      if (a.value && !okA) { msg = out.dataset.short; cls = 'warn-text'; }
      else if (okA && b.value && a.value !== b.value) { msg = out.dataset.mismatch; cls = 'danger-text'; }
      else if (okA && a.value === b.value) { msg = out.dataset.ok; cls = 'ok-text'; }
      out.textContent = msg;
      out.className = 'pin-check small ' + cls;
      btn.disabled = !(okA && a.value === b.value);
    };
    [a, b].forEach(i => i.addEventListener('input', () => { i.value = i.value.replace(/\D/g, ''); check(); }));
  });
})();

// Wi-Fi dialog: when it opens, the tablet is asked what it sees (POST …/wifi/scan, command
// wifi_scan) and the answer is polled. Nearby networks join with a tap; a saved network opens
// its details (connection, IP settings, proxy, privacy, metered) to change or forget it. The
// tablet keeps every change under a failsafe: without Citadel for 10 minutes it puts the Wi-Fi
// back as it was. Forgetting the network in use needs another saved network in range.
// The answer is kept for 60 s so reopening the dialog is instant.
(() => {
  const dlg = document.getElementById('dlg-wifi');
  if (!dlg) return;
  const T = k => dlg.dataset['t' + k.replace(/(^|-)([a-z])/g, (m, a, c) => c.toUpperCase())] || '';
  const fill = (s, o) => s.replace(/\{(\w+)\}/g, (m, k) => o[k] ?? m);
  const $ = s => dlg.querySelector(s);
  const near = $('[data-wifi-near]'), saved = $('[data-wifi-saved]'), foot = $('[data-wifi-foot]');
  const now = $('[data-wifi-now]'), count = $('[data-wifi-count]'), refresh = $('[data-wifi-refresh]');
  const join = $('[data-wifi-join]'), net = $('[data-wifi-net]'), forgetForm = document.getElementById('wifi-forget');
  const csrf = dlg.dataset.csrf;
  const removeAction = forgetForm.action;
  const LOCK = '<svg class="i lock" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>';
  const CHEV = '<svg class="i chev" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>';
  const TRASH = '<svg class="i" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/></svg>';
  let last = null, lastAt = 0, busy = false, initial = '';

  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const secName = s => T(s);
  const go = name => window.lvsDialog.step(dlg, name);
  function bars(n) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 20 16'); svg.setAttribute('class', 'bars b' + n); svg.setAttribute('aria-hidden', 'true');
    [[2, 13, 3], [7, 10, 6], [12, 7, 9], [17, 4, 12]].forEach(([x, y, h], i) => {
      const r = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
      r.setAttribute('x', x - 1.5); r.setAttribute('y', y); r.setAttribute('width', 3); r.setAttribute('height', h); r.setAttribute('rx', 1);
      if (i < n) r.setAttribute('class', 'on');
      svg.append(r);
    });
    return svg;
  }
  // forgetting the network in use: only with another saved network in range (where it goes next)
  const nextFor = ssid => !last || ssid !== last.current ? '' :
    (last.visible.find(v => v.saved && v.ssid !== ssid && v.bars >= 1) || {}).ssid || null;
  function forgetConfirm(ssid) {
    const n = nextFor(ssid);
    return n ? fill(T('forget-alt'), {s: ssid, n}) : fill(T('forget-q'), {s: ssid});
  }
  function skeleton(msg) {
    near.replaceChildren(...[0, 1, 2, 3].map(() => el('div', 'net skel')));
    foot.textContent = msg;
    foot.className = 'net-foot searching';
  }
  function guard(d) {
    dlg.querySelectorAll('[data-wifi-guard]').forEach(g => {
      g.hidden = !d.guard;
      if (d.guard) g.querySelector('span').textContent = fill(T('guard'), {
        at: new Date(d.guard.until * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})});
    });
  }
  function render(d) {
    const cur = d.current;
    now.textContent = cur ? fill(T('now'), {s: cur}) : T('notnow');
    guard(d);
    near.replaceChildren();
    if (!d.visible.length) near.append(el('p', 'net-empty', T('none')));
    d.visible.forEach(n => {
      const b = el('button', 'net' + (n.ssid === cur ? ' current' : ''));
      b.type = 'button';
      b.append(bars(n.bars));
      const main = el('span', 'net-main');
      main.append(el('strong', '', n.ssid), el('small', '', [secName(n.security), n.band + ' GHz'].join(' · ')));
      b.append(main);
      const tags = el('span', 'net-tags');
      if (n.ssid === cur) tags.append(el('span', 'badge ok', T('connected')));
      else if (n.saved) tags.append(el('span', 'badge', T('saved')));
      if (n.security !== 'open' && n.security !== 'owe') tags.insertAdjacentHTML('beforeend', LOCK);
      b.append(tags);
      if (n.security === 'eap') { b.disabled = true; b.title = T('eapno'); }
      // a saved network opens its details; a new one asks for the password
      b.addEventListener('click', () => {
        const s = n.saved && d.saved.find(x => x.ssid === n.ssid);
        s ? openNet(s) : openJoin(n);
      });
      near.append(b);
    });
    saved.replaceChildren();
    if (!d.saved.length) saved.append(el('p', 'net-empty', T('nosaved')));
    d.saved.forEach(n => {
      const row = el('div', 'net net-row' + (n.ssid === cur ? ' current' : ''));
      const open = el('button', 'net-open');
      open.type = 'button';
      const v = d.visible.find(x => x.ssid === n.ssid);
      open.append(bars(v ? v.bars : 0));
      const main = el('span', 'net-main');
      const extra = [secName(n.security), n.ip.mode === 'static' ? `${T('static')} ${n.ip.address}` : '',
        n.hidden ? T('hidden') : '', n.proxy.mode !== 'none' ? 'proxy' : ''].filter(Boolean);
      main.append(el('strong', '', n.ssid), el('small', '', extra.join(' · ')));
      open.append(main);
      const tags = el('span', 'net-tags');
      if (n.ssid === cur) tags.append(el('span', 'badge ok', T('connected')));
      tags.insertAdjacentHTML('beforeend', CHEV);
      open.append(tags);
      open.addEventListener('click', () => openNet(n));
      row.append(open);
      const f = el('form', 'inline net-del');
      f.method = 'post'; f.action = removeAction;
      const blocked = nextFor(n.ssid) === null;
      f.dataset.confirm = forgetConfirm(n.ssid); f.dataset.confirmOk = T('forget'); f.dataset.danger = '';
      const h1 = el('input'); h1.type = 'hidden'; h1.name = 'csrf'; h1.value = csrf;
      const h2 = el('input'); h2.type = 'hidden'; h2.name = 'ssid'; h2.value = n.ssid;
      const btn = el('button', 'icon-btn danger-text'); btn.type = 'submit';
      btn.innerHTML = TRASH;
      btn.title = blocked ? T('forget-no') : T('forget'); btn.setAttribute('aria-label', btn.title);
      btn.disabled = blocked;
      f.append(h1, h2, btn);
      row.append(f);
      saved.append(row);
    });
    count.textContent = d.saved.length || '';
    foot.className = 'net-foot';
    foot.textContent = T('ago');
  }
  function openJoin(n) {
    join.querySelector('[name=ssid]').value = n.ssid;
    join.querySelector('[name=security]').value = n.security;
    join.querySelector('[data-join-ssid]').textContent = n.ssid;
    join.querySelector('[data-join-meta]').textContent = [secName(n.security), n.band + ' GHz'].join(' · ');
    const open = n.security === 'open' || n.security === 'owe';
    const pw = join.querySelector('[data-join-pw]');
    pw.hidden = open;
    const input = pw.querySelector('input');
    input.required = !open; input.disabled = open; input.value = '';
    const note = join.querySelector('[data-join-note]');
    note.hidden = !n.saved;
    note.querySelector('span').textContent = T('update');
    go('join');
    if (!open) setTimeout(() => input.focus(), 80);
  }

  // ---------- details of a saved network ----------
  const mask = p => [0, 1, 2, 3].map(i => 256 - 2 ** (8 - Math.max(0, Math.min(8, p - i * 8)))).map(x => x === 256 ? 0 : x).join('.');
  const channel = f => f >= 5925 ? (f - 5950) / 5 : f >= 4900 ? (f - 5000) / 5 : f === 2484 ? 14 : (f - 2407) / 5;
  function fact(k, v, cls) {
    const d = el('div', 'nf' + (cls ? ' ' + cls : ''));
    d.append(el('span', 'nf-k', k));
    const val = el('span', 'nf-v mono');
    (Array.isArray(v) ? v : [v]).forEach((x, i) => { if (i) val.append(el('br')); val.append(x); });
    d.append(val);
    return d;
  }
  function setRadio(name, value) {
    const r = net.querySelector(`input[name=${name}][value="${value}"]`);
    if (r) r.checked = true;
  }
  function when() {
    net.querySelectorAll('[data-when]').forEach(x => {
      const [k, v] = x.dataset.when.split('=');
      x.hidden = net.querySelector(`input[name=${k}]:checked`)?.value !== v;
    });
    const p = parseInt(net.elements.prefix.value, 10);
    net.querySelector('[data-net-mask]').textContent = p >= 1 && p <= 32 ? `${T('mask')}: ${mask(p)}` : '';
    const changed = state() !== initial;
    net.querySelector('[data-net-save]').disabled = !changed;
  }
  const state = () => JSON.stringify([...new FormData(net)].filter(([k]) => k !== 'csrf'));
  function openNet(n) {
    const isCur = last && n.ssid === last.current;
    const link = isCur ? last.link : null;
    const v = last && last.visible.find(x => x.ssid === n.ssid);
    net.reset();
    net.elements.ssid.value = n.ssid;
    net.querySelector('[data-net-ssid]').textContent = n.ssid;
    net.querySelector('[data-net-meta]').textContent = [secName(n.security), v ? v.band + ' GHz' : '', isCur ? T('connected') : ''].filter(Boolean).join(' · ');
    // connection facts, as Android's "Network details"
    const facts = net.querySelector('[data-net-facts]');
    facts.replaceChildren();
    if (link) {
      if (link.ipv4) facts.append(fact(T('ip'), `${link.ipv4}/${link.prefix}`));
      if (link.gateway) facts.append(fact(T('gw'), link.gateway));
      if (link.prefix) facts.append(fact(T('mask'), mask(link.prefix)));
      facts.append(fact(T('dns'), link.dns.length ? link.dns : '—'));
      facts.append(fact(T('signal'), `${link.rssi} dBm`));
      facts.append(fact(T('speed'), `${link.speed} Mbps`));
      facts.append(fact(T('freq'), `${link.freq} MHz · ${fill(T('channel'), {n: channel(link.freq)})}`));
      facts.append(fact(T('mac'), link.mac || '—'));
      facts.append(fact(T('internet'), link.validated ? T('ok') : T('noint'), link.validated ? 'ok' : 'warn'));
      const pd = last.private_dns || {};
      facts.append(fact(T('pdns'), pd.mode === 'hostname' ? pd.host : pd.mode === 'off' ? T('pdns-off') : T('pdns-auto')));
      if (link.ipv6 && link.ipv6.length) facts.append(fact(T('ipv6'), link.ipv6, 'wide'));
    }
    facts.hidden = !link;
    net.querySelector('[data-net-away]').hidden = !!link;
    // settings as saved on the tablet
    setRadio('ip', n.ip.mode);
    const ip = n.ip.mode === 'static' ? n.ip : {};
    net.elements.address.value = ip.address || '';
    net.elements.prefix.value = ip.prefix || '';
    net.elements.gateway.value = ip.gateway || '';
    net.elements.dns1.value = (ip.dns || [])[0] || '';
    net.elements.dns2.value = (ip.dns || [])[1] || '';
    setRadio('proxy', n.proxy.mode);
    net.elements.proxy_host.value = n.proxy.host || '';
    net.elements.proxy_port.value = n.proxy.port || '';
    net.elements.proxy_exclude.value = n.proxy.exclude || '';
    net.elements.proxy_pac.value = n.proxy.pac || '';
    setRadio('mac', n.mac);
    setRadio('metered', n.metered);
    net.elements.autojoin.checked = n.autojoin;
    net.elements.hidden.checked = n.hidden;
    const pwRow = net.querySelector('[data-net-pw]');
    pwRow.hidden = !(n.security === 'psk' || n.security === 'sae');
    // with DHCP the DNS servers come from the network: say which ones, and how to choose others
    net.querySelector('[data-net-dnsnote]').textContent =
      link && link.dns.length && n.ip.mode !== 'static' ? fill(T('dnsdhcp'), {d: link.dns.join(', ')}) : T('dnsdhcp0');
    // forget: same rule as the list
    const nx = nextFor(n.ssid);
    const fb = net.querySelector('[data-net-forget]');
    fb.disabled = nx === null;
    const why = net.querySelector('[data-net-forget-why]');
    why.hidden = nx !== null;
    why.textContent = T('forget-no');
    forgetForm.elements.ssid.value = n.ssid;
    forgetForm.dataset.confirm = forgetConfirm(n.ssid);
    net.dataset.link = link ? JSON.stringify(link) : '';
    initial = state();
    when();
    go('net');
  }
  net.addEventListener('input', when);
  net.addEventListener('change', e => {
    // to static: start from the address the tablet has now, like Android's form
    if (e.target.name === 'ip' && e.target.value === 'static' && !net.elements.address.value && net.dataset.link) {
      const l = JSON.parse(net.dataset.link);
      net.elements.address.value = l.ipv4 || '';
      net.elements.prefix.value = l.prefix || '';
      net.elements.gateway.value = l.gateway || '';
      net.elements.dns1.value = (l.dns || []).filter(x => !x.includes(':'))[0] || '';
      net.elements.dns2.value = (l.dns || []).filter(x => !x.includes(':'))[1] || '';
    }
    when();
  });
  net.addEventListener('submit', () => {
    // the address fields of a hidden section are not sent
    net.querySelectorAll('[data-when][hidden] input').forEach(i => { i.disabled = true; });
  });

  // ---------- scan ----------
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  async function scan(force) {
    if (busy) return;
    if (!force && last && Date.now() - lastAt < 60000) return render(last);
    busy = true;
    refresh.classList.add('spin');
    skeleton(T('searching'));
    try {
      const body = new FormData(); body.append('csrf', csrf);
      const r = await fetch(dlg.dataset.scan, {method: 'POST', body, credentials: 'same-origin'});
      if (!r.ok) throw new Error(r.status);
      const {id, online} = await r.json();
      if (!online) foot.textContent = T('waiting');
      for (let i = 0; i < 60; i++) {
        await sleep(i < 10 ? 600 : 1200);
        const s = await (await fetch(`${dlg.dataset.scan}/${id}`, {credentials: 'same-origin', cache: 'no-store'})).json();
        if (s.state === 'done' && s.data) { last = s.data; lastAt = Date.now(); render(last); return; }
        if (s.state === 'failed' || s.state === 'expired') throw new Error(s.error || s.state);
        if (!dlg.open) return;
      }
      throw new Error('timeout');
    } catch (e) {
      near.replaceChildren(el('p', 'net-empty', T('failed') + (e.message && !/^\d+$|timeout/.test(e.message) ? ` (${e.message})` : '')));
      foot.textContent = '';
    } finally {
      busy = false;
      refresh.classList.remove('spin');
    }
  }
  dlg.addEventListener('dlg:open', () => scan(false));
  refresh.addEventListener('click', () => scan(true));
  const byname = dlg.querySelector('form.net-byname');
  byname.querySelector('input[name=ssid]').addEventListener('input', e => {
    byname.dataset.confirm = fill(T('forget-q'), {s: e.target.value.trim() || '…'});
  });
})();

// Stackshot: the progress bar of a running one (CSS custom properties: no inline styles under
// the CSP), and the start button off while one runs.
(() => {
  const setup = () => {
    document.querySelectorAll('.ss-progress[data-dur]').forEach(p => {
      p.style.setProperty('--dur', p.dataset.dur + 's');
      p.style.setProperty('--at', -Math.min(+p.dataset.at, +p.dataset.dur) + 's');
    });
    const btn = document.querySelector('form.ss-start button[type=submit]');
    if (btn) btn.disabled = !!document.querySelector('.ss-list .ss-pending');
  };
  setup();
  document.addEventListener('lvs:part', setup);
})();
