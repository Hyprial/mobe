import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';

export async function clickAndRead(page, check, group, proof = {}) {
  const signal = 'confirm_' + randomUUID().replaceAll('-', '');
  proof.clicked = false;
  await check.evaluate((element, { key, group }) => {
    const original = window.fetch;
    const state = { clicked: false, sent: false, write: false, complete: false };
    const isVerify = button => button.textContent.trim() === '核实结果';
    const panel = isVerify(element) ? element.closest('aside.ui-object-panel') : null;
    const mark = event => {
      if (!event.isTrusted || state.clicked) return;
      const path = event.composedPath();
      if (path.includes(element)) {
        state.clicked = true;
      } else if (!element.isConnected && panel?.isConnected && path.includes(panel)) {
        const candidates = [...panel.querySelectorAll('button')].filter(isVerify);
        state.clicked = candidates.length === 1 && path.includes(candidates[0]);
      }
    };
    document.addEventListener('click', mark, true);
    window.fetch = function (input, init) {
      const pending = original.call(this, input, init);
      if (!state.clicked) return pending;
      const url = new URL(input.url ?? input, location.href);
      if (url.origin !== location.origin) return pending;
      if (/\/daemon\/request\/conversations\.members\.(add|remove)$/.test(url.pathname)) state.write = true;
      if (!state.sent && url.pathname.endsWith('/daemon/request/conversations.get')
          && typeof init?.body === 'string' && JSON.parse(init.body).conversationId === group) {
        state.sent = true;
        pending.then(response => response.ok && response.clone().json())
          .then(body => { state.body = body; }, () => { state.body = null; })
          .finally(() => { state.complete = true; });
      }
      return pending;
    };
    window[key] = { state, restore() {
      window.fetch = original;
      document.removeEventListener('click', mark, true);
      delete window[key];
    } };
  }, { key: signal, group });
  try {
    await check.click();
    await page.waitForFunction(key => window[key].state.complete || window[key].state.write, signal);
    const state = await page.evaluate(key => window[key].state, signal);
    assert.ok(!state.write, '只读核实期间发起了成员变更');
    assert.ok(state.clicked && state.sent && state.body);
    return state.body;
  } finally {
    proof.clicked = await page.evaluate(key => {
      const { state, restore } = window[key];
      restore();
      return state.clicked;
    }, signal);
  }
}
