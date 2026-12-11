// Terminal on the license page: a shell on the tablet through Citadel's WebSocket.
// The shell has no TTY: no prompt or echo from the tablet, so the page shows "$ command".
(() => {
  const box = document.querySelector('[data-terminal]');
  if (!box) return;
  const out = box.querySelector('.term-out');
  const input = box.querySelector('.term-in');
  const state = box.querySelector('.term-state');
  const openBtn = box.querySelector('.term-open');
  const t = key => box.dataset[key];
  const history = [];
  let pos = 0, ws = null;

  function write(text, cls) {
    const span = document.createElement('span');
    if (cls) span.className = cls;
    span.textContent = text;
    out.appendChild(span);
    while (out.childNodes.length > 2000) out.removeChild(out.firstChild);
    out.scrollTop = out.scrollHeight;
  }

  function setState(text, on) {
    state.textContent = text;
    input.disabled = !on;
    openBtn.hidden = on;
    if (on) input.focus();
  }

  function open() {
    openBtn.closest('.term').classList.add('used');     // expanded from the first opening on
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    ws = new WebSocket(`${proto}//${location.host}${t('terminal')}`);
    setState(t('connecting'), false);
    ws.onopen = () => setState(t('ready'), true);
    ws.onmessage = e => {
      const m = JSON.parse(e.data);
      if (m.t === 'shell_out') write(m.data);
      else if (m.t === 'shell_exit') write(`[exit ${m.code}]\n`, 'muted');
      else if (m.t === 'shell_error' || m.t === 'error') write(`[${m.msg}]\n`, 'danger-text');
    };
    ws.onclose = () => { ws = null; setState(t('closed'), false); };
  }

  openBtn.addEventListener('click', open);
  input.addEventListener('keydown', e => {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    if (e.key === 'Enter') {
      const line = input.value;
      write(`$ ${line}\n`, 'term-cmd');
      ws.send(JSON.stringify({t: 'in', data: line + '\n'}));
      if (line.trim()) history.push(line);
      pos = history.length;
      input.value = '';
    } else if (e.key === 'ArrowUp' && pos > 0) {
      input.value = history[--pos]; e.preventDefault();
    } else if (e.key === 'ArrowDown') {
      pos = Math.min(pos + 1, history.length); input.value = history[pos] || ''; e.preventDefault();
    } else if (e.key === 'c' && e.ctrlKey && input.selectionStart === input.selectionEnd) {
      ws.send(JSON.stringify({t: 'interrupt'})); write('^C\n', 'muted'); e.preventDefault();
    } else if (e.key === 'l' && e.ctrlKey) {
      out.textContent = ''; e.preventDefault();
    }
  });
})();
