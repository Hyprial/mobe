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

export async function unreadPreview(root, ids) {
  const unseen = '.notifications-row__dot--unseen';
  const item = '[data-notification-id]';
  const rows = Array.from(root.querySelectorAll(item));
  const expected = new Set(ids);
  if (!rows.length || rows.length !== ids.length || expected.size !== ids.length ||
    root.querySelectorAll(unseen).length !== ids.length || typeof IntersectionObserver !== 'function') return false;
  const markers = new Map();
  for (const row of rows) {
    const dots = row.querySelectorAll(unseen);
    if (!expected.delete(row.dataset.notificationId) || dots.length !== 1 || dots[0].closest(item) !== row ||
      row.parentElement.closest(item)) return false;
    markers.set(row, { dot: dots[0], id: row.dataset.notificationId });
  }
  const entries = await new Promise(resolve => {
    const seen = new Map();
    const observer = new IntersectionObserver(batch => {
      for (const entry of batch) seen.set(entry.target, entry);
      if (seen.size === rows.length * 2) finish(seen);
    });
    function finish(result) {
      observer.disconnect();
      clearTimeout(timer);
      resolve(result);
    }
    const timer = setTimeout(() => finish(null), 1000);
    for (const [row, { dot }] of markers) {
      observer.observe(row);
      observer.observe(dot);
    }
  });
  if (!entries || root.querySelectorAll(item).length !== rows.length || root.querySelectorAll(unseen).length !== rows.length) return false;
  const inside = (point, bounds) => point.left >= bounds.left - 0.5 && point.right <= bounds.right + 0.5 &&
    point.top >= bounds.top - 0.5 && point.bottom <= bounds.bottom + 0.5;
  const layer = root.closest('.app-popover') ?? root;
  const expectedMarker = (row, rect) => {
    let top = 0, bottom = root.ownerDocument.defaultView.innerHeight;
    for (let el = row.parentElement; layer.contains(el); el = el.parentElement) {
      if (el.scrollHeight <= el.clientHeight || !/^(auto|scroll)$/.test(getComputedStyle(el).overflowY)) continue;
      const start = el.getBoundingClientRect().top + el.clientTop;
      top = Math.max(top, start);
      bottom = Math.min(bottom, start + el.clientHeight);
    }
    return { left: rect.left, right: rect.right, top: Math.max(top, rect.top), bottom: Math.min(bottom, rect.bottom) };
  };
  let confirmed = false;
  for (const [row, { dot, id }] of markers) {
    if (!root.contains(row) || row.dataset.notificationId !== id || dot.closest(item) !== row ||
      !dot.matches(unseen) || !dot.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
    const frame = entries.get(row);
    const marker = entries.get(dot);
    const rect = marker.boundingClientRect;
    if (rect.width <= 0 || rect.height <= 0 || !inside(rect, frame.boundingClientRect)) return false;
    const part = expectedMarker(row, rect);
    if (part.bottom <= part.top) continue;
    for (const entry of [frame, marker]) {
      const area = entry.intersectionRect;
      if (!entry.isIntersecting || area.width <= 0 || area.height <= 0 || !inside(part, area)) return false;
    }
    const x = (part.left + part.right) / 2;
    const y = (part.top + part.bottom) / 2;
    const hit = root.ownerDocument.elementFromPoint(x, y);
    let target = dot;
    while (target !== row && getComputedStyle(target).pointerEvents === 'none') target = target.parentElement;
    if (hit !== target && !dot.contains(hit)) return false;
    confirmed = true;
  }
  return confirmed;
}
