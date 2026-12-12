// Admin → Alerts: only the fields of the chosen access (none, token, user and password).
(() => {
  const form = document.querySelector('[data-alerts-form]');
  if (!form) return;
  const show = () => {
    const auth = form.querySelector('input[name=auth]:checked')?.value || 'none';
    form.querySelectorAll('[data-auth-for]').forEach(el => { el.hidden = el.dataset.authFor !== auth; });
  };
  form.querySelectorAll('input[name=auth]').forEach(r => r.addEventListener('change', show));
  show();
})();
