// Stackshot report: a cursor shared by all the charts (value of each series at that moment),
// the findings filter, the details and screenshot dialogs, the widths of the app timeline.
(() => {
  // app timeline: widths from data-w (no inline styles under the CSP)
  document.querySelectorAll('.ss-app[data-w]').forEach(a => { a.style.flexGrow = Math.max(+a.dataset.w, .4); });

  // ---- charts: one cursor for all ----
  const box = document.querySelector('[data-ss-charts]');
  if (box) {
    const t = JSON.parse(box.dataset.t);
    const span = t[t.length - 1] || 1;
    const charts = [...box.querySelectorAll('.ss-chart')].map(f => ({
      f, values: JSON.parse(f.dataset.values), unit: f.dataset.unit,
      line: f.querySelector('line.cursor'), now: f.querySelector('.ss-now'), svg: f.querySelector('svg'),
    }));
    const label = document.querySelector('[data-ss-cursor]');
    const at = x => {               // index of the sample nearest to x (0..1)
      const want = x * span;
      let lo = 0, hi = t.length - 1;
      while (lo < hi) { const m = (lo + hi) >> 1; if (t[m] < want) lo = m + 1; else hi = m; }
      return lo > 0 && want - t[lo - 1] < t[lo] - want ? lo - 1 : lo;
    };
    const show = i => {
      for (const c of charts) {
        const vb = c.svg.viewBox.baseVal.width;
        const x = (i == null ? -10 : t[i] / span * vb);
        c.line.setAttribute('x1', x); c.line.setAttribute('x2', x);
        const v = i == null ? null : c.values[i];
        c.now.textContent = i == null ? '' : (v == null ? '·' : `→ ${v} ${c.unit}`);
      }
      label.textContent = i == null ? ' ' : `+${t[i].toFixed(1)} s`;
      box.classList.toggle('cursor-on', i != null);
    };
    for (const c of charts) {
      c.svg.addEventListener('pointermove', e => {
        const r = c.svg.getBoundingClientRect();
        show(at(Math.min(1, Math.max(0, (e.clientX - r.left) / r.width))));
      });
      c.svg.addEventListener('pointerleave', () => show(null));
    }
  }

  // ---- findings: all, or only problems (critical and warnings) ----
  const seg = document.querySelector('[data-ss-filter]');
  seg?.addEventListener('click', e => {
    const b = e.target.closest('button[data-f]');
    if (!b) return;
    seg.querySelectorAll('button').forEach(x => x.setAttribute('aria-selected', x === b ? 'true' : 'false'));
    document.querySelectorAll('.finding').forEach(li => { li.hidden = b.dataset.f === 'problems' && li.dataset.sev === 'info'; });
  });

  // ---- dialogs: examples of a finding, a screenshot in large ----
  const dlg = document.getElementById('dlg-ss');
  if (!dlg) return;
  const title = dlg.querySelector('[data-ss-title]'), body = dlg.querySelector('[data-ss-body]');
  document.addEventListener('click', e => {
    const ex = e.target.closest('[data-ss-example]');
    const shot = e.target.closest('[data-ss-shot]');
    if (!ex && !shot) return;
    body.replaceChildren();
    if (ex) {
      const li = ex.closest('.finding');
      title.textContent = li.querySelector('strong').textContent;
      body.append(li.querySelector('template').content.cloneNode(true));
    } else {
      title.textContent = shot.querySelector('span').textContent;
      const img = document.createElement('img');
      img.src = shot.dataset.ssShot; img.alt = shot.querySelector('img').alt; img.className = 'ss-big';
      body.append(img);
    }
    window.lvsDialog.open(dlg, ex || shot);
  });
})();
