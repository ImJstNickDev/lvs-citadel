// Passkeys (WebAuthn) for LVS Citadel: registration on /account, login on /login.
(() => {
  const supported = !!(window.PublicKeyCredential && navigator.credentials);
  if (!supported) {
    document.querySelectorAll('[data-passkey], [data-passkey-only]').forEach(el => { el.hidden = true; });
    document.querySelectorAll('[data-passkey-unsupported]').forEach(el => { el.hidden = false; });
    return;
  }
  const toBuf = s => {
    s = s.replace(/-/g, '+').replace(/_/g, '/');
    s += '='.repeat((4 - s.length % 4) % 4);
    return Uint8Array.from(atob(s), c => c.charCodeAt(0)).buffer;
  };
  const toB64u = b => btoa(String.fromCharCode(...new Uint8Array(b)))
    .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  async function post(url, body, csrf) {
    const headers = { 'Content-Type': 'application/json' };
    if (csrf) headers['X-CSRF-Token'] = csrf;
    const r = await fetch(url, { method: 'POST', headers, credentials: 'same-origin', body: JSON.stringify(body || {}) });
    if (!r.ok) throw new Error((await r.text()) || String(r.status));
    return r.json();
  }
  function fail(btn, e) {
    const out = document.getElementById(btn.dataset.status);
    if (!out || (e && e.name === 'NotAllowedError')) return;   // user cancelled
    out.textContent = `${btn.dataset.error} (${e.message || e})`;
    out.hidden = false;
  }

  document.querySelectorAll('[data-passkey="register"]').forEach(btn => btn.addEventListener('click', async () => {
    const csrf = btn.dataset.csrf;
    const name = document.getElementById(btn.dataset.nameInput);
    btn.disabled = true;
    try {
      const o = await post('/account/passkeys/options', null, csrf);
      o.challenge = toBuf(o.challenge);
      o.user.id = toBuf(o.user.id);
      (o.excludeCredentials || []).forEach(c => { c.id = toBuf(c.id); });
      const cred = await navigator.credentials.create({ publicKey: o });
      const r = cred.response;
      const credential = {
        id: cred.id, rawId: toB64u(cred.rawId), type: cred.type,
        authenticatorAttachment: cred.authenticatorAttachment || undefined,
        clientExtensionResults: cred.getClientExtensionResults(),
        response: {
          clientDataJSON: toB64u(r.clientDataJSON),
          attestationObject: toB64u(r.attestationObject),
          transports: r.getTransports ? r.getTransports() : [],
        },
      };
      const res = await post('/account/passkeys/verify', { credential, name: name ? name.value : '' }, csrf);
      location.href = res.redirect;
    } catch (e) { fail(btn, e); } finally { btn.disabled = false; }
  }));

  document.querySelectorAll('[data-passkey="login"]').forEach(btn => btn.addEventListener('click', async () => {
    btn.disabled = true;
    try {
      const o = await post('/login/passkey/options');
      o.challenge = toBuf(o.challenge);
      (o.allowCredentials || []).forEach(c => { c.id = toBuf(c.id); });
      const cred = await navigator.credentials.get({ publicKey: o });
      const r = cred.response;
      const credential = {
        id: cred.id, rawId: toB64u(cred.rawId), type: cred.type,
        authenticatorAttachment: cred.authenticatorAttachment || undefined,
        clientExtensionResults: cred.getClientExtensionResults(),
        response: {
          clientDataJSON: toB64u(r.clientDataJSON),
          authenticatorData: toB64u(r.authenticatorData),
          signature: toB64u(r.signature),
          userHandle: r.userHandle ? toB64u(r.userHandle) : null,
        },
      };
      const res = await post('/login/passkey/verify', { credential, next: btn.dataset.next });
      location.href = res.redirect;
    } catch (e) { fail(btn, e); } finally { btn.disabled = false; }
  }));
})();
