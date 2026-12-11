// Dialogs (native <dialog>, opened as modals):
//   <button data-dialog="id"> opens <dialog id="id" class="dlg">; [data-close] inside closes it;
//   a click on the backdrop or Esc closes it too, with the closing animation.
// Confirmations: forms with data-confirm="question" ask in a dialog (data-confirm-ok = button
//   text; a danger button in the form makes it a red one).
// Output viewer: buttons with data-output open the command output kept next to them
//   (<template data-output-of>) in a large viewer with a filter, copy and download.
(() => {
  const DURATION = 180;

  // Focus a field once the dialog has opened, unless a field in it already has the focus
  // (a quick click or typing must not be moved to another field).
  function focusLater(d, f, ms) {
    setTimeout(() => {
      const a = document.activeElement;
      if (a && a !== f && d.contains(a) && a.matches('input, textarea, select, [contenteditable]')) return;
      f.focus();
    }, ms);
  }

  function open(d, opener) {
    if (!d || d.open) return;
    d._opener = opener || null;
    d.classList.remove('closing');
    d.showModal();
    const f = d.querySelector('[autofocus]');
    if (f) focusLater(d, f, 30);
    d.dispatchEvent(new CustomEvent('dlg:open', {detail: opener}));
  }

  function close(d) {
    if (!d || !d.open || d.classList.contains('closing')) return;
    d.classList.add('closing');
    setTimeout(() => {
      d.classList.remove('closing');
      d.close();
      step(d, null);                                   // back to the first step for next time
      if (d._opener && document.contains(d._opener) && !document.querySelector('dialog[open]')) d._opener.focus({preventScroll: true});
    }, DURATION);
  }

  // Steps inside a dialog: <… class="dlg-step" data-step="name">, buttons [data-step-to="name"].
  function step(d, name) {
    const steps = [...d.querySelectorAll('.dlg-step[data-step]')];
    if (!steps.length) return;
    const target = name ? steps.find(s => s.dataset.step === name) : steps[0];
    const back = name && steps.indexOf(target) < steps.findIndex(s => !s.hidden);
    steps.forEach(s => { s.hidden = s !== target; });
    if (name) {
      target.classList.remove('in-l', 'in-r');
      void target.offsetWidth;
      target.classList.add(back ? 'in-l' : 'in-r');
      const f = target.querySelector('textarea, input:not([type=hidden])');
      if (f) focusLater(d, f, 60);
    }
  }
  window.lvsDialog = {open, close, step};

  document.addEventListener('click', e => {
    const opener = e.target.closest('[data-dialog]');
    if (opener) {
      e.preventDefault();
      const from = opener.closest('dialog');
      if (from && opener.hasAttribute('data-close')) {     // from one dialog to another
        close(from);
        setTimeout(() => open(document.getElementById(opener.dataset.dialog), from._opener), DURATION);
      } else {
        open(document.getElementById(opener.dataset.dialog), opener);
      }
      return;
    }
    const to = e.target.closest('[data-step-to]');
    if (to && to.closest('dialog')) {
      e.preventDefault();
      step(to.closest('dialog'), to.dataset.stepTo);
      return;
    }
    const closer = e.target.closest('[data-close]');
    if (closer) {
      e.preventDefault();
      close(closer.closest('dialog'));
      return;
    }
    // a click on the backdrop lands on the <dialog> element itself, outside its box
    if (e.target instanceof HTMLDialogElement && e.target.open) {
      const r = e.target.getBoundingClientRect();
      const inside = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
      if (!inside) close(e.target);
    }
  });
  document.addEventListener('cancel', e => {           // Esc
    if (e.target instanceof HTMLDialogElement) { e.preventDefault(); close(e.target); }
  }, true);

  // ---- confirmations
  const confirmDlg = document.getElementById('confirm-dialog');
  let pending = null;
  document.addEventListener('submit', e => {
    const form = e.target;
    const q = form.dataset && form.dataset.confirm;
    if (!q || form.dataset.confirmed === '1' || !confirmDlg) return;
    e.preventDefault();
    pending = {form, submitter: e.submitter};
    confirmDlg.querySelector('.confirm-text').textContent = q;
    const ok = confirmDlg.querySelector('.confirm-ok');
    const danger = !!form.querySelector('button.danger') || form.dataset.danger !== undefined;
    ok.className = 'confirm-ok ' + (danger ? 'danger' : 'primary');
    ok.textContent = form.dataset.confirmOk || (e.submitter && e.submitter.textContent.trim()) || ok.dataset.default;
    confirmDlg.classList.toggle('is-danger', danger);
    open(confirmDlg, e.submitter);
    setTimeout(() => ok.focus(), 40);
  });
  if (confirmDlg) {
    confirmDlg.querySelector('.confirm-ok').addEventListener('click', () => {
      if (!pending) return;
      const {form, submitter} = pending;
      pending = null;
      form.dataset.confirmed = '1';
      close(confirmDlg);
      setTimeout(() => {
        if (form.requestSubmit) form.requestSubmit(submitter && submitter.form === form ? submitter : undefined);
        else form.submit();
        delete form.dataset.confirmed;
      }, DURATION / 2);
    });
  }

  // ---- output viewer
  const viewer = document.getElementById('output-dialog');
  if (viewer) {
    const pre = viewer.querySelector('.viewer-lines');
    const filter = viewer.querySelector('.viewer-filter');
    const count = viewer.querySelector('.viewer-count');
    let raw = '', name = 'output.txt';
    // logcat threadtime: "12-10 05:18:46.150  2807  2818 W tag: msg"
    const level = line => {
      const m = /^\S+ \S+\s+\d+\s+\d+ ([VDIWEF]) /.exec(line) || /^([VDIWEF])\//.exec(line);
      return m ? m[1] : 'x';
    };
    function render() {
      const q = filter.value.trim().toLowerCase();
      const lines = raw.split('\n');
      pre.textContent = '';
      let shown = 0;
      const frag = document.createDocumentFragment();
      lines.forEach((line, i) => {
        const at = q ? line.toLowerCase().indexOf(q) : -1;
        if (q && at < 0) return;
        shown++;
        const row = document.createElement('span');
        row.className = 'ln lv-' + level(line);
        const no = document.createElement('i');
        no.textContent = i + 1;
        const text = document.createElement('span');
        if (q) {
          const mark = document.createElement('mark');
          mark.textContent = line.slice(at, at + q.length);
          text.append(line.slice(0, at), mark, line.slice(at + q.length));
        } else {
          text.append(line || ' ');
        }
        row.append(no, text);
        frag.append(row);
      });
      pre.append(frag);
      count.textContent = q ? `${shown} / ${lines.length}` : `${lines.length}`;
    }
    filter.addEventListener('input', render);
    document.addEventListener('click', e => {
      const b = e.target.closest('[data-output]');
      if (!b) return;
      const tpl = b.parentElement.querySelector('template[data-output-of]');
      if (!tpl) return;
      raw = tpl.content.textContent.replace(/\n$/, '');
      name = `${b.dataset.output || 'output'}.txt`;
      viewer.querySelector('.viewer-title').textContent = b.dataset.title || '';
      viewer.querySelector('.viewer-meta').textContent = b.dataset.meta || '';
      filter.value = '';
      render();
      open(viewer, b);
      setTimeout(() => filter.focus(), 40);
    });
    viewer.querySelector('.viewer-copy').addEventListener('click', async ev => {
      const btn = ev.currentTarget;
      try {
        await navigator.clipboard.writeText(raw);
      } catch (err) {                      // no clipboard API (plain http): select the text instead
        const r = document.createRange(); r.selectNodeContents(pre);
        const s = getSelection(); s.removeAllRanges(); s.addRange(r);
        document.execCommand && document.execCommand('copy');
      }
      btn.classList.add('done');
      setTimeout(() => btn.classList.remove('done'), 1400);
    });
    viewer.querySelector('.viewer-download').addEventListener('click', () => {
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob([raw], {type: 'text/plain'}));
      a.download = name;
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    });
  }

  document.querySelectorAll('dialog[data-open-now]').forEach(d => open(d));
  document.querySelectorAll('[data-print]').forEach(b => b.addEventListener('click', () => window.print()));
})();
