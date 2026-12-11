// Parts of a page marked data-live="/url" are reloaded when Citadel says they changed: the
// element with data-events="/url" opens a Server-Sent Events stream that names the changed
// part ("device", "commands"). A slow reload stays as a fallback. For a license page the
// stream also keeps the tablet in live mode.
(() => {
  const parts = [...document.querySelectorAll('[data-live]')];
  if (!parts.length) return;
  async function load(el) {
    try {
      const r = await fetch(el.dataset.live, {credentials: 'same-origin', cache: 'no-store'});
      if (!r.ok || !(r.headers.get('content-type') || '').startsWith('text/html')) return;
      const html = await r.text();
      if (el.innerHTML === html) return;
      // not while the person is typing in it (a reload would lose the text)
      if (el.contains(document.activeElement) && /INPUT|TEXTAREA/.test(document.activeElement.tagName)) return;
      el.innerHTML = html;
      document.dispatchEvent(new CustomEvent('lvs:part', {detail: el}));
    } catch (e) { /* offline: the next event or the fallback reloads it */ }
  }
  // an element reloads on the events named in data-on (default: the last part of its URL)
  const byName = name => parts.filter(el =>
    (el.dataset.on || '').split(' ').includes(name) || el.dataset.live.endsWith('/' + name));
  const src = document.querySelector('[data-events]');
  if (src && window.EventSource) {
    const es = new EventSource(src.dataset.events);
    es.addEventListener('changed', e => byName(e.data).forEach(load));
    es.addEventListener('open', () => parts.forEach(load));     // after a reconnect
  }
  setInterval(() => { if (document.visibilityState === 'visible') parts.forEach(load); }, 30000);
})();
