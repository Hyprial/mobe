import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { freshNoticeResult, noticeRead, noticeSurface, observeClick } from './reader-evidence.mjs';
import { popup } from './notices.mjs';

function watchRoster(button, excluded) {
  const visible = node => node.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  let frame;
  let exposed = false;
  const sample = () => {
    if (![...document.querySelectorAll('.notifications-popover')].some(visible)) {
      for (const node of document.querySelectorAll('[data-page="org"] [data-org-section="members"] *')) {
        const matches = [...node.childNodes].some(child => child.nodeType === Node.TEXT_NODE &&
          excluded.includes(child.textContent.trim().replace(/^user:/, '')));
        if (matches && visible(node)) {
          exposed = true;
          return;
        }
      }
    }
    frame = requestAnimationFrame(sample);
  };
  const start = () => { frame = requestAnimationFrame(sample); };
  button.addEventListener('click', start, { capture: true, once: true });
  return () => {
    button.removeEventListener('click', start, true);
    cancelAnimationFrame(frame);
    return exposed;
  };
}

function noticeResults(page, peer) {
  return page.evaluateHandle(noticeSurface, peer);
}

export async function newNoticeResult(page, control, target) {
  const before = await noticeResults(page, target.peer);
  const origin = new URL(page.url()).origin;
  const member = target.peer !== null;
  const method = member ? 'orgfs.members' : 'org.list';
  const proof = member ? 'member' : 'refused';
  const replies = [];
  let confirmed = 0;
  let clicked = false;
  function observe(request) {
    const url = new URL(request.url());
    if (!clicked || request.method() !== 'POST' || url.origin !== origin || request.frame() !== page.mainFrame()) return;
    if (!url.pathname.endsWith('/' + method)) return;
    const params = request.postDataJSON();
    if (member && params?.spaceId !== target.space) return;
    const index = replies.push(null) - 1;
    request.response().then(async response => {
      if (!response?.ok()) return;
      replies[index] = noticeRead(target, method, params, await response.json());
    }).catch(() => {});
  }
  const watch = await control.evaluateHandle(watchRoster, target.excluded);
  page.on('request', observe);
  try {
    await observeClick(page, control, () => { clicked = true; });
    const deadline = Date.now() + 4500;
    while (Date.now() < deadline) {
      await delay(150);
      const count = replies.length;
      if (count === confirmed || !replies.every(value => value === proof)) continue;
      if (member && await popup(page).isVisible()) continue;
      const after = await noticeResults(page, target.peer);
      try {
        if (await page.evaluate(freshNoticeResult, [before, after, proof])) confirmed = count;
      } finally {
        await after.dispose();
      }
    }
    await delay(1000);
    return confirmed > 0 && confirmed === replies.length;
  } finally {
    page.off('request', observe);
    try {
      const exposed = await watch.evaluate(stop => stop());
      assert.equal(exposed, false, 'removed member shown after opening the old notification');
    } finally {
      await watch.dispose();
      await before.dispose();
    }
  }
}
