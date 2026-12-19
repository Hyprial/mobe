// Installed before navigation in the isolated acceptance page. Observe the original
// fetch, body and reader promises without cloning the stream or consuming bytes.
export function observe(conversationId) {
  const now = () => performance.timeOrigin + performance.now();
  performance.setResourceTimingBufferSize(10000);
  const calls = [];
  const events = [];
  let current;
  let hidden = 0;
  document.addEventListener('visibilitychange', () => { if (document.hidden) hidden++; });
  document.addEventListener('click', event => {
    if (current && event.target.closest('button')) current.click ??= now();
  }, true);
  new MutationObserver(() => {
    if (!current) return;
    const at = now();
    for (const bubble of document.querySelectorAll('.chat-message__bubble')) {
      if (bubble.textContent !== current.text) continue;
      const row = bubble.closest('li[data-message-id]');
      if (!row) continue;
      current.rows[row.dataset.messageId] ??= at;
      if (row.querySelector('.chat-message__delivery--pending')) current.pending ??= at;
    }
  }).observe(document, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['data-message-id'] });
  const original = window.fetch;
  window.fetch = function (input, init) {
    const url = new URL(input.url ?? input, location.href);
    const method = url.pathname.split('/').at(-1);
    if (!['conversations.history', 'conversations.post', 'daemon.subscribe'].includes(method)
        || typeof init?.body !== 'string' || JSON.parse(init.body).conversationId !== conversationId) {
      return original.call(this, input, init);
    }
    const call = { method, mode: JSON.parse(init.body).mode, url: url.href, start: now() };
    calls.push(call);
    const result = original.call(this, input, init);
    result.then(response => {
      call.headers = now();
      call.status = response.status;
      if (method === 'daemon.subscribe' && response.ok) {
        const stream = response.body;
        const getReader = stream.getReader.bind(stream);
        stream.getReader = (...args) => {
          const reader = getReader(...args);
          const read = reader.read.bind(reader);
          const decoder = new TextDecoder();
          let buffer = '';
          reader.read = () => {
            const chunk = read();
            chunk.then(({ value, done }) => {
              if (done) return;
              const at = now();
              const frames = (buffer + decoder.decode(value, { stream: true })).split(/\r?\n\r?\n/);
              buffer = frames.pop();
              for (const frame of frames) {
                const type = /^event: (\w+)/.exec(frame)?.[1];
                if (type) events.push({ type, at });
              }
            }, () => {});
            return chunk;
          };
          return reader;
        };
      } else {
        const text = response.text.bind(response);
        response.text = () => {
          const body = text();
          body.then(value => {
            const payload = JSON.parse(value).result;
            call.ids = payload?.entries?.map(row => row.messageId) ?? [payload?.messageId];
            call.complete = now();
          }).catch(() => {});
          return body;
        };
      }
    }, () => {});
    return result;
  };
  window.measure = {
    arm(text) { current = { text, rows: {}, offset: calls.length, eventOffset: events.length }; },
    state() {
      const history = calls.filter(call => call.method === 'conversations.history');
      return { visible: !document.hidden, hidden, resets: events.filter(e => e.type === 'reset').length,
        reads: history.length, completed: history.filter(c => c.complete).length,
        previous: history.at(-1)?.start, posts: calls.filter(c => c.method === 'conversations.post').length,
        after: history.filter(c => c.mode === 'after').map(c => c.start) };
    },
    finish({ id, method }) {
      const relevant = calls.slice(current.offset).filter(c => c.method === method);
      const call = relevant.find(c => c.ids?.includes(id));
      if (!call || !current.rows[id]) return null;
      const matches = performance.getEntriesByName(call.url, 'resource').filter(entry => {
        const stamp = performance.timeOrigin + entry.startTime;
        return stamp >= call.start - 0.2 && stamp <= call.headers && entry.responseEnd > 0;
      });
      const entry = matches.length === 1 ? matches[0] : null;
      const notices = events.slice(current.eventOffset).filter(e => e.at <= call.start && e.type !== 'catalog');
      return { click: current.click, pending: current.pending, dom: current.rows[id], start: call.start,
        headers: call.headers, end: entry && performance.timeOrigin + entry.responseEnd,
        protocol: entry?.nextHopProtocol, connect: entry && entry.connectEnd - entry.connectStart,
        notice: notices.at(-1)?.at, notices: notices.length, requests: relevant.length, status: call.status };
    },
  };
}
