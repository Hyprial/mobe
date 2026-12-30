/** F27.07. The shell or the list can scroll. Page movement and an earlier automatic scroll do not count.
 * Sample before default scrolling. With a passive listener Chromium can scroll past the row before delivery.
 */
export function observeScroll(row) {
  const id = row.dataset.notificationId;
  const root = row.closest('.notifications-popover');
  const layer = root?.closest('.app-popover') ?? root;
  const hosts = [];
  for (let el = row.parentElement; layer?.contains(el); el = el.parentElement) {
    if (el.scrollHeight > el.clientHeight && /^(auto|scroll)$/.test(getComputedStyle(el).overflowY)) {
      hosts.push(el);
    }
  }
  const position = host => row.getBoundingClientRect().top - host.getBoundingClientRect().top;
  let initial;
  function wheel(event) {
    if (!initial && event.isTrusted && event.deltaY > 0) {
      initial = hosts.map(host => ({ host, top: host.scrollTop, offset: position(host) }));
    }
  }
  row.addEventListener('wheel', wheel, { capture: true, passive: false });
  return {
    moved() {
      if (!initial || !row.isConnected || !id || row.dataset.notificationId !== id
        || !root?.contains(row) || !layer.contains(root)) return false;
      return initial.some(({ host, top, offset }) =>
        host.contains(row) && layer.contains(host) && host.scrollTop > top && position(host) < offset);
    },
    stop() { row.removeEventListener('wheel', wheel, true); },
  };
}

export function unreadPreview(root, ids) {
  const unseen = '.notifications-row__dot--unseen';
  const rows = root.querySelectorAll('[data-notification-id]');
  const expected = new Set(ids);
  if (rows.length !== ids.length || root.querySelectorAll(unseen).length !== ids.length) return false;
  for (const row of rows) {
    const dots = row.querySelectorAll(unseen);
    if (!expected.delete(row.dataset.notificationId) || dots.length !== 1) return false;
    const [dot] = dots;
    const rect = dot.getBoundingClientRect();
    if (!dot.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })
      || rect.width <= 0 || rect.height <= 0) return false;
  }
  return expected.size === 0;
}
