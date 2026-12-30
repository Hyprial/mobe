import assert from 'node:assert/strict';
import { afterEach, test, vi } from 'vitest';
import { observeScroll, unreadPreview } from './preview-evidence.mjs';

const originalHit = Object.getOwnPropertyDescriptor(document, 'elementFromPoint');

afterEach(() => {
  document.body.replaceChildren();
  vi.unstubAllGlobals();
  if (originalHit) Object.defineProperty(document, 'elementFromPoint', originalHit);
  else delete document.elementFromPoint;
});

function arrange({ scroller = 'layer', initial = 0, separate = false } = {}) {
  document.body.innerHTML = `
    <main>
      <div class="app-popover">
        <div class="frame">
          <div class="notifications-popover">
            <header></header>
            <ul>
              <li data-notification-id="B"><i class="notifications-row__dot--unseen"></i></li>
              <li data-notification-id="A"><i class="notifications-row__dot--unseen"></i></li>
            </ul>
          </div>
        </div>
      </div>
    </main>`;
  const root = document.querySelector('.notifications-popover');
  const row = root.querySelector('li');
  const layer = document.querySelector('.app-popover');
  const nodes = {
    layer, root, list: row.parentElement, page: document.querySelector('main'), header: root.querySelector('header'),
  };
  const host = nodes[scroller];
  host.style.overflowY = 'auto';
  Object.defineProperties(host, { scrollHeight: { value: 690 }, clientHeight: { value: 200 } });
  host.scrollTop = initial;
  let offset = 0;
  let wheel;
  let options;
  const listen = row.addEventListener.bind(row);
  row.addEventListener = (name, handler, opt) => {
    if (name === 'wheel') {
      wheel = handler;
      options = opt;
    } else listen(name, handler, opt);
  };
  row.removeEventListener = (name, handler) => {
    if (name === 'wheel' && handler === wheel) wheel = undefined;
  };
  for (const node of document.querySelectorAll('*')) {
    node.checkVisibility = () => !node.closest('[hidden],.transparent');
    node.getBoundingClientRect = () => {
      const top = 10 + offset + (node === row ? 50 - (separate ? 0 : host.scrollTop - initial) : 0);
      return { width: 160, height: 32, top, bottom: top + 32 };
    };
  }
  const box = (left, top, width, height) => ({ left, top, right: left + width, bottom: top + height, width, height });
  const second = row.nextElementSibling;
  const [one, two] = root.querySelectorAll('i');
  const firstRect = row.getBoundingClientRect;
  row.getBoundingClientRect = () => box(10, firstRect().top, 160, 32);
  second.getBoundingClientRect = () => box(10, firstRect().top + 32, 160, 32);
  one.getBoundingClientRect = () => box(18, row.getBoundingClientRect().top + 10, 8, 8);
  two.getBoundingClientRect = () => box(18, second.getBoundingClientRect().top + 10, 8, 8);
  const clipped = new Set();
  const cropped = new Map();
  let disconnected = false;
  vi.stubGlobal('IntersectionObserver', class {
    targets = new Set();
    constructor(callback) {
      queueMicrotask(() => callback([...this.targets].map(target => {
        const bounds = target.getBoundingClientRect();
        const inView = !clipped.has(target);
        return {
          target, isIntersecting: inView, intersectionRatio: Number(inView),
          boundingClientRect: bounds, intersectionRect: inView ? (cropped.get(target) ?? bounds) : box(0, 0, 0, 0),
        };
      })));
    }
    observe(node) { this.targets.add(node); }
    disconnect() { disconnected = true; }
  });
  Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: (x, y) => {
    return [one, two].find(dot => {
      const bounds = dot.getBoundingClientRect();
      return x >= bounds.left && x <= bounds.right && y >= bounds.top && y <= bounds.bottom;
    }) ?? null;
  } });
  const control = observeScroll(row);
  return {
    ...nodes, host, row, control, clipped, second, one, two, box, cropped, disconnected: () => disconnected,
    roll: (delta = 490, trusted = true) => wheel?.({ isTrusted: trusted, deltaY: delta }),
    listening: () => !!wheel,
    options,
    movePage: () => { offset -= 100; },
  };
}

test('listen before the browser scrolls past the hovered row without cancelling default movement', () => {
  const desk = arrange();
  assert.equal(desk.options?.capture, true);
  assert.equal(desk.options?.passive, false);
  desk.roll();
  desk.control.stop();
  assert.equal(desk.listening(), false);
});

for (const scroller of ['layer', 'root', 'list']) {
  test('a user wheel moves the original item inside the ' + scroller, () => {
    const desk = arrange({ scroller, initial: 30 });
    assert.equal(desk.control.moved(), false);
    desk.roll();
    assert.equal(desk.control.moved(), false);
    desk.host.scrollTop += 130;
    assert.equal(desk.control.moved(), true);
    desk.control.stop();
    assert.equal(desk.listening(), false);
  });
}

test('moving the whole popup or just a nested decoration cannot prove scrolling', () => {
  const desk = arrange();
  desk.roll();
  desk.header.scrollTop = 10;
  desk.movePage();
  assert.equal(desk.control.moved(), false);
});

for (const scroller of ['page', 'header']) {
  test('scroll outside the item chain is rejected in the ' + scroller, () => {
    const desk = arrange({ scroller });
    desk.roll();
    desk.host.scrollTop = 100;
    assert.equal(desk.control.moved(), false);
    desk.control.stop();
    assert.equal(desk.listening(), false);
  });
}

test('a counter change without row movement is not a scroll', () => {
  const desk = arrange({ scroller: 'list', separate: true });
  desk.roll();
  desk.host.scrollTop = 100;
  assert.equal(desk.control.moved(), false);
});

test('an earlier automatic scroll cannot stand in for the new wheel movement', () => {
  const desk = arrange({ scroller: 'root' });
  desk.host.scrollTop = 80;
  assert.equal(desk.control.moved(), false);
  desk.roll();
  assert.equal(desk.control.moved(), false);
  desk.host.scrollTop = 120;
  assert.equal(desk.control.moved(), true);
});

for (const [name, args] of [['untrusted', [80, false]], ['horizontal', [0]], ['upward', [-40]]]) {
  test(name + ' input cannot prove scrolling down with the mouse', () => {
    const desk = arrange({ scroller: 'list' });
    desk.roll(...args);
    desk.host.scrollTop = 80;
    assert.equal(desk.control.moved(), false);
    desk.control.stop();
    assert.equal(desk.listening(), false);
  });
}

for (const change of ['id', 'detach', 'parent']) {
  test('the same item and popup are required after a scroll (' + change + ')', () => {
    const desk = arrange({ scroller: 'list' });
    desk.roll();
    desk.host.scrollTop = 160;
    if (change === 'id') desk.row.dataset.notificationId = 'C';
    if (change === 'detach') desk.layer.remove();
    if (change === 'parent') desk.page.appendChild(desk.list);
    assert.equal(desk.control.moved(), false);
  });
}

test('preview keeps one unread marker on each original event independent of DOM order', async () => {
  const desk = arrange();
  assert.equal(await unreadPreview(desk.root, ['A', 'B']), true);
  desk.list.appendChild(desk.row);
  assert.equal(await unreadPreview(desk.root, ['A', 'B']), true);
});

for (const change of ['wrong', 'duplicate', 'moved', 'hidden', 'transparent', 'missing', 'extra']) {
  test('the number of dots alone cannot confirm the preview (' + change + ')', async () => {
    const { root, row, list } = arrange();
    const dot = row.firstElementChild;
    if (change === 'wrong') row.dataset.notificationId = 'C';
    if (change === 'duplicate') row.dataset.notificationId = 'A';
    if (change === 'moved') row.nextElementSibling.appendChild(dot);
    if (change === 'hidden') row.hidden = true;
    if (change === 'transparent') dot.className += ' transparent';
    if (change === 'missing') dot.remove();
    if (change === 'extra') list.appendChild(dot.cloneNode(true));
    assert.equal(await unreadPreview(root, ['A', 'B']), false);
  });
}

for (const change of ['next row', 'outside row', 'clipped', 'overlaid', 'borrowed', 'no visible rows']) {
  test('preview rejects a marker that cannot identify its original notification (' + change + ')', async () => {
    const { root, row, second, one, two, box, clipped } = arrange();
    if (change === 'next row') one.getBoundingClientRect = () => two.getBoundingClientRect();
    if (change === 'outside row') one.getBoundingClientRect = () => box(180, 70, 8, 8);
    if (change === 'clipped') clipped.add(one);
    if (change === 'overlaid') Object.defineProperty(document, 'elementFromPoint', { value: () => row });
    if (change === 'borrowed') {
      root.append(one);
      row.append(second);
    }
    if (change === 'no visible rows') for (const node of [row, one, second, two]) clipped.add(node);
    assert.equal(await unreadPreview(root, ['A', 'B']), false);
  });
}

test('a normal off-screen row retains its own dot and the visible row must still show one', async () => {
  const { root, host, row, one, two, clipped, disconnected } = arrange();
  host.scrollTop = 82;
  clipped.add(row);
  clipped.add(one);
  assert.equal(await unreadPreview(root, ['A', 'B']), true);
  assert.ok(disconnected());
  clipped.add(two);
  assert.equal(await unreadPreview(root, ['A', 'B']), false);
});

test('an unavailable visibility observation cannot confirm the displayed preview', async () => {
  const { root } = arrange();
  vi.stubGlobal('IntersectionObserver', undefined);
  assert.equal(await unreadPreview(root, ['A', 'B']), false);
});

for (const scroller of ['layer', 'root', 'list']) {
  test(scroller + ' cannot exempt a visible row whose clip hides its own dot', async () => {
    const { root, row, one, box, clipped, cropped } = arrange({ scroller });
    clipped.add(one);
    const { left, top, width, height } = row.getBoundingClientRect();
    cropped.set(row, box(left + 24, top, width - 24, height));
    assert.equal(await unreadPreview(root, ['A', 'B']), false);
    clipped.delete(one);
    cropped.set(row, box(left + 2, top, width - 2, height));
    assert.equal(await unreadPreview(root, ['A', 'B']), true);
  });

  test(scroller + ' distinguishes a fully clipped row from a row above the scroll window', async () => {
    const { root, host, row, one, clipped } = arrange({ scroller });
    clipped.add(row);
    clipped.add(one);
    assert.equal(await unreadPreview(root, ['A', 'B']), false);
    host.scrollTop = 82;
    assert.equal(await unreadPreview(root, ['A', 'B']), true);
    host.scrollTop = 0;
    assert.equal(await unreadPreview(root, ['A', 'B']), false);
  });
}

for (const scroller of ['layer', 'root', 'list']) {
  for (const edge of ['top', 'bottom']) {
    test(scroller + ' checks the visible part of a dot at the ' + edge + ' edge', async () => {
      const { root, one, row, host, box, clipped, cropped } = arrange({ scroller });
      const top = host.getBoundingClientRect().top + host.clientTop;
      const bottom = top + host.clientHeight;
      for (const height of [7, 3, 1]) {
        const y = edge === 'top' ? top + height - 8 : bottom - height;
        const start = Math.max(top, y);
        row.getBoundingClientRect = () => box(10, y - 10, 160, 32);
        cropped.set(row, box(10, Math.max(top, y - 10), 160, Math.min(bottom, y + 22) - Math.max(top, y - 10)));
        cropped.set(one, box(18, start, 8, height));
        assert.equal(await unreadPreview(root, ['A', 'B']), true);
        clipped.add(one);
        assert.equal(await unreadPreview(root, ['A', 'B']), false);
        clipped.delete(one);
        cropped.set(row, box(30, start, 140, height));
        assert.equal(await unreadPreview(root, ['A', 'B']), false);
        if (height > 1) {
          cropped.set(row, box(10, start, 160, height));
          cropped.set(one, box(18, start, 8, height - 1));
          assert.equal(await unreadPreview(root, ['A', 'B']), false);
        }
      }
      row.getBoundingClientRect = () => box(10, edge === 'top' ? top - 18 : bottom - 10, 160, 32);
      clipped.add(one);
      assert.equal(await unreadPreview(root, ['A', 'B']), true);
    });
  }
}

test('a missing row on reopen fails the result and the empty preview still runs', async () => {
  const outcomes = {};
  const seen = [];
  const events = [{ id: 'B' }];
  const handle = { evaluate: async () => true, dispose: async () => {} };
  const popup = { evaluate: async () => true };
  const page = { setViewportSize: async () => {}, mouse: { wheel: async () => {} } };
  vi.doMock('../support/home.mjs', () => ({ waitFor: async check => assert.ok(await check()) }));
  vi.doMock('./journey.mjs', () => ({
    product: async (code, exercise) => {
      assert.equal(code, 'F27.07');
      await exercise({ check: async (step, run) => {
        try {
          await run();
          outcomes[step] ??= 'PASS';
          return true;
        } catch (error) {
          if (error.name !== 'TimeoutError') throw error;
          outcomes[step] = 'FAIL';
          return false;
        }
      } });
    },
    button: () => ({ count: async () => 0 }),
  }));
  vi.doMock('./notices.mjs', () => ({
    noticeDesk: async (n, run) => run({ page, count: () => 0, fixture: { events: n ? events : [] } }),
    snapshot: async () => [], settle: async () => [], badge: async () => {},
    popup: () => popup, row: () => ({ hover: async () => {}, evaluateHandle: async () => handle }),
    dismiss: async () => {},
    show: async (_, item) => {
      seen.push(item?.id ?? 'empty');
      if (seen.length === 2) throw Object.assign(new Error('missing original row'), { name: 'TimeoutError' });
    },
  }));
  try {
    await import('./notice-preview.mjs');
    assert.deepEqual(outcomes, { action: 'PASS', outcome: 'FAIL', recovery: 'PASS' });
    assert.deepEqual(seen, ['B', 'B', 'empty']);
  } finally {
    vi.doUnmock('../support/home.mjs');
    vi.doUnmock('./journey.mjs');
    vi.doUnmock('./notices.mjs');
    vi.resetModules();
  }
});
