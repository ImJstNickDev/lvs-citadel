// Images → Wallpapers: the preview follows the text settings as they change (rendered by
// Citadel with the chosen license number, nothing saved until "Save"); a click on the picture
// moves the text there; picking a file uploads it at once.
(() => {
  const root = document.getElementById('branding-editor');
  if (!root) return;
  const number = root.querySelector('[data-preview-number]');

  root.querySelectorAll('form[data-autosubmit] input[type=file]').forEach(input => {
    input.addEventListener('change', () => { if (input.files.length) input.form.requestSubmit(); });
  });

  root.querySelectorAll('[data-kind]').forEach(box => {
    const kind = box.dataset.kind;
    const form = box.querySelector('[data-brand-form]');
    if (!form) return;
    const img = box.querySelector('[data-preview-img]');
    const dot = box.querySelector('[data-preview-dot]');
    const dirty = form.querySelector('[data-dirty]');
    const saved = new URLSearchParams(new FormData(form)).toString();
    let timer = null;

    const params = () => {
      const q = new URLSearchParams();
      for (const [k, v] of new FormData(form)) if (k !== 'csrf') q.set(k, v);
      return q;
    };

    function placeDot() {
      const w = +img.dataset.w, h = +img.dataset.h;
      if (!w || !h) return;
      dot.style.left = `${(+form.x.value / w) * 100}%`;
      dot.style.top = `${(+form.y.value / h) * 100}%`;
    }

    function refresh() {
      placeDot();
      const now = new URLSearchParams(new FormData(form)).toString();
      dirty.hidden = now === saved;
      clearTimeout(timer);
      timer = setTimeout(() => {
        const q = params();
        q.set('license', number.value);
        const next = `/branding/${kind}.png?${q}`;
        const probe = new Image();                 // swap only once it has loaded: no flicker
        probe.onload = () => { img.src = next; box.classList.remove('bad'); };
        probe.onerror = () => box.classList.add('bad');
        probe.src = next;
      }, 220);
    }

    form.addEventListener('input', refresh);
    number.addEventListener('change', refresh);
    img.addEventListener('click', e => {
      const r = img.getBoundingClientRect();
      form.x.value = Math.round(((e.clientX - r.left) / r.width) * +img.dataset.w);
      form.y.value = Math.round(((e.clientY - r.top) / r.height) * +img.dataset.h);
      refresh();
    });
    placeDot();
  });
})();
