import { delay } from '../support/home.mjs';
import { freshNoticeResult, noticeRead, noticeSurface, observeClick } from './reader-evidence.mjs';
import { popup } from './notices.mjs';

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
    await before.dispose();
  }
}
