import assert from 'node:assert/strict';
import { afterEach, test } from 'vitest';
import { observeScroll, unreadPreview } from './preview-evidence.mjs';

afterEach(() => { document.body.replaceChildren(); });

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
  const control = observeScroll(row);
  return {
    ...nodes, host, row, control,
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

test('preview keeps one unread marker on each original event independent of DOM order', () => {
  const desk = arrange();
  assert.equal(unreadPreview(desk.root, ['A', 'B']), true);
  desk.list.appendChild(desk.row);
  assert.equal(unreadPreview(desk.root, ['A', 'B']), true);
});

for (const change of ['wrong', 'duplicate', 'moved', 'hidden', 'transparent', 'missing', 'extra']) {
  test('the number of dots alone cannot confirm the preview (' + change + ')', () => {
    const { root, row, list } = arrange();
    const dot = row.firstElementChild;
    if (change === 'wrong') row.dataset.notificationId = 'C';
    if (change === 'duplicate') row.dataset.notificationId = 'A';
    if (change === 'moved') row.nextElementSibling.appendChild(dot);
    if (change === 'hidden') row.hidden = true;
    if (change === 'transparent') dot.className += ' transparent';
    if (change === 'missing') dot.remove();
    if (change === 'extra') list.appendChild(dot.cloneNode(true));
    assert.equal(unreadPreview(root, ['A', 'B']), false);
  });
}
