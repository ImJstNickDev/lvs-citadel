// Image builds followed live (_build_live.html): the queue position, then the phase, a bar,
// the percentage and the time left; the tab title shows the percentage. When the build ends
// the page reloads, and a desktop notification says so if the tab is in the background (the
// browser asks for permission once, from the "Notify me" button).
(() => {
  const boxes = [...document.querySelectorAll('[data-build-live]')];
  if (!boxes.length) return;
  const title = document.title;
  const fmt = (s, o) => String(s || '').replace(/\{(\w+)\}/g, (_, k) => (o[k] ?? ''));
  const canNotify = 'Notification' in window && window.isSecureContext;

  const left = s => {
    if (s < 60) return `${Math.max(5, Math.round(s / 5) * 5)} s`;
    return `${Math.ceil(s / 60)} min`;
  };

  function notify(box, st) {
    if (!canNotify || Notification.permission !== 'granted' || !document.hidden) return;
    const d = box.dataset;
    try {
      const n = new Notification(fmt(st.state === 'done' ? d.tDone : d.tFailed, {name: st.name}),
                                 {tag: 'lvs-build-' + st.id, icon: '/static/favicon.svg'});
      n.onclick = () => { window.focus(); n.close(); };
    } catch (e) { /* some browsers only notify from a service worker */ }
  }

  function bell(box) {
    if (!canNotify || Notification.permission !== 'default') return;
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'link small build-bell';
    b.textContent = box.dataset.tBell;
    b.addEventListener('click', async () => {
      await Notification.requestPermission();
      document.querySelectorAll('.build-bell').forEach(x => x.remove());
    });
    box.appendChild(b);
  }

  function paint(box, st) {
    const bar = box.querySelector('progress');
    const pct = box.querySelector('[data-build-pct]');
    const eta = box.querySelector('[data-build-eta]');
    if (st.state === 'running' && box.dataset.state !== 'running') {
      const badge = box.closest('li, tr')?.querySelector('.badge');    // drawn as "queued" with the page
      if (badge) badge.textContent = box.dataset.tRunning;
    }
    box.dataset.state = st.state;
    if (st.label) box.querySelector('[data-build-label]').textContent = st.label;
    if (st.state === 'running' && typeof st.fraction === 'number') {
      bar.value = Math.round(st.fraction * 1000);
      const p = Math.floor(st.fraction * 100);
      pct.textContent = `${p}%`;
      eta.textContent = st.eta != null ? fmt(box.dataset.tEta, {time: left(st.eta)}) : '';
      return p;
    }
    bar.removeAttribute('value');            // indeterminate while queued or starting
    pct.textContent = eta.textContent = '';
    return null;
  }

  function follow(box) {
    const id = box.dataset.buildLive;
    bell(box);
    async function tick() {
      let next = document.hidden ? 4000 : 1000;
      try {
        const r = await fetch(box.dataset.stateUrl || `/builds/${id}/state`, {credentials: 'same-origin', headers: {Accept: 'application/json'}});
        if (r.ok) {
          const st = await r.json();
          if (st.state === 'done' || st.state === 'failed') {
            notify(box, st);
            document.title = title;
            if (document.hidden) document.addEventListener('visibilitychange', () => location.reload(), {once: true});
            else location.reload();
            return;
          }
          const p = paint(box, st);
          if (box === boxes[0]) document.title = p == null ? title : `${p}% · ${title}`;
        } else if (r.status === 404) {
          return;                              // deleted meanwhile
        }
      } catch (e) {
        next = 5000;                           // offline for a moment: try again
      }
      setTimeout(tick, next);
    }
    tick();
  }

  boxes.forEach(follow);
})();
