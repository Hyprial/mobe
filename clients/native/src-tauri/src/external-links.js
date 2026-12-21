(() => {
  const channel = 'http://mobe-shell.invalid/';
  const pending = new Map();
  let next = 0;
  const send = (path, params) => { location.href = channel + path + '?' + new URLSearchParams(params); };
  Object.defineProperty(window, '__mobeShellSettle', {
    value: (id, answer) => {
      const settle = pending.get(id);
      if (settle) { pending.delete(id); settle(answer); }
    },
  });
  Object.defineProperty(window, 'mobeNativeShell', {
    value: Object.freeze({
      relaunch: () => { location.href = channel + 'relaunch'; },
      openAuthorization: url => new Promise(resolve => {
        const id = ++next;
        const timer = setTimeout(() => {
          if (pending.delete(id)) resolve({ ok: false, opened: false, code: 'NATIVE_OPEN_TIMEOUT', retryable: true });
        }, 10000);
        pending.set(id, answer => { clearTimeout(timer); resolve(answer); });
        send('authorize', { id: String(id), url: String(url) });
      }),
    }),
  });
  window.addEventListener('click', event => {
    if (!event.isTrusted || event.defaultPrevented || event.button !== 0) return;
    const link = event.composedPath().find(node => node instanceof HTMLAnchorElement && node.hasAttribute('href'));
    if (!link || link.hasAttribute('download')) return;
    if ((link.protocol !== 'http:' && link.protocol !== 'https:') || link.origin === location.origin) return;
    event.preventDefault();
    send('open', { url: link.href });
  });
})();
