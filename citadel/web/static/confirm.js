// Ask before submitting forms marked with data-confirm="question".
document.addEventListener('submit', e => {
  const q = e.target.dataset && e.target.dataset.confirm;
  if (q && !window.confirm(q)) e.preventDefault();
});
document.querySelectorAll('[data-print]').forEach(b => b.addEventListener('click', () => window.print()));
