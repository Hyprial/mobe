import assert from 'node:assert/strict';

export function previewReceipt({ events: [a, b], preview, previewWrites }) {
  assert.ok(a.id && b.id && a.id !== b.id && a.seq < b.seq && a.unseen === true && b.unseen === true);
  assert.deepEqual(preview, [[b.id, true], [a.id, true]]);
  assert.deepEqual(previewWrites, []);
}

export function offlineReceipt({ events: [a, b], failed, visible, offline, offlineWrites }) {
  assert.equal(failed, true);
  assert.equal(visible, false);
  assert.deepEqual(offline, [[b.id, true], [a.id, true]]);
  assert.deepEqual(offlineWrites, []);
}

export function trackConfirmations(session, frame, endpoint) {
  const network = [];
  session.on('Network.requestWillBeSent', ({ requestId, frameId, request, timestamp }) => {
    if (request.method !== 'POST' || request.url !== endpoint) return;
    network.push({ id: requestId, main: frameId === frame, sent: timestamp, responses: [] });
  });
  session.on('Network.responseReceived', ({ requestId, response }) => {
    network.find(item => item.id === requestId)?.responses.push(response.status);
  });
  session.on('Network.loadingFailed', ({ requestId }) => {
    const item = network.find(write => write.id === requestId);
    if (item) item.failed = true;
  });
  return network;
}

function confirmation({ network }) {
  assert.ok(Array.isArray(network) && network.length <= 1, 'Expected at most one confirmation request');
  const [write] = network;
  if (write) {
    assert.ok(write.main && typeof write.id === 'string' && write.id && Number.isFinite(write.sent));
    assert.ok(!write.failed && Array.isArray(write.responses));
    if (write.responses.length) assert.deepEqual(write.responses, [200]);
  }
  return write;
}

export async function recoverVisit({ events: [a, b], opening }, { sample, writes, reveal, retry, wait }) {
  let applied = false;
  const requested = () => {
    const attempts = writes();
    if (attempts.length) assert.deepEqual(attempts, [{ eventId: b.id }]);
    const write = confirmation(opening);
    return attempts.length === 1 || !!write;
  };
  const inspect = async () => {
    const { items, count } = await sample();
    const seen = items?.[0]?.[1] === false;
    assert.deepEqual(items, [[b.id, !seen], [a.id, true]]);
    assert.ok(count === 1 || count === 2);
    if (seen || applied) assert.equal(count, 1);
    if (applied) assert.ok(seen);
    applied = seen;
    const issued = requested();
    if (seen && writes().length === 1 && confirmation(opening)?.responses.length === 1) return 'complete';
    return issued || seen || count === 1 ? 'pending' : 'unread';
  };
  if (await inspect() === 'unread' && !requested()) {
    try {
      await reveal();
      if (await inspect() === 'unread' && !requested()) await retry();
    } catch (error) {
      if (error.name !== 'TimeoutError' || !requested()) throw error;
    }
  }
  await wait(async () => await inspect() === 'complete', 'one confirmed member notification after reconnect', 8500);
  return opening.retried === undefined || confirmation(opening).sent < opening.retried;
}

export async function finalAttempts(expected, { writes, count, badge, stable }) {
  await badge();
  await stable();
  const attempts = writes();
  assert.equal(count(), expected.length);
  assert.deepEqual(attempts, expected);
  return attempts;
}

export function openReceipt(receipt) {
  offlineReceipt(receipt);
  const { clicked, online } = receipt.opening;
  assert.ok(Number.isFinite(online) && online > clicked);
  onlineReceipt(receipt);
}

export function onlineReceipt(receipt) {
  previewReceipt(receipt);
  const { clicked, online, changes, dispatch } = receipt.opening;
  const write = confirmation(receipt.opening);
  assert.ok(write && write.responses.length === 1);
  const { sent } = write;
  assert.ok(Number.isFinite(clicked) && Number.isFinite(sent) && clicked > 0 && sent > clicked);
  assert.ok(dispatch?.length === 1 && dispatch[0][1] === true &&
    Number.isFinite(dispatch[0][0]) && dispatch[0][0] < sent, 'Member not visible at confirmation dispatch');
  const last = changes.filter(([at]) => at <= dispatch[0][0]).at(-1);
  assert.ok(last && last[1] === true && last[0] > Math.max(clicked, online ?? clicked),
    'Expected the target member to be presented before confirming the notification');
  const { reply } = receipt;
  assert.ok(reply?.method === 'notifications.seen' && reply.schemaVersion === 1 &&
    reply.ok === true && reply.dispatch === 'dispatched' && reply.result?.unseenCount === 1);
  const { events: [a, b], first, reopened, repeated, dots, aUnread, bUnread, original, firstWrites, finalWrites } = receipt;
  assert.equal(original, true);
  assert.deepEqual(firstWrites, [{ eventId: b.id }]);
  assert.deepEqual(finalWrites, firstWrites);
  assert.equal(bUnread, 0);
  const after = [[b.id, false], [a.id, true]];
  assert.deepEqual(first, after);
  assert.deepEqual(reopened, after);
  assert.deepEqual(repeated, after);
  assert.deepEqual([dots, aUnread], [1, 1]);
}

export function visitorIdentity(members, space, peer) {
  const matches = members.filter(member => member.user === 'user:' + peer);
  assert.equal(matches.length, 1);
  assert.equal(matches[0].space_id, space);
  assert.ok(!Object.hasOwn(matches[0], 'uidRef'));
}

export const visitorRefusal = /(?:成员|组织)读取失败|(?:成员身份|名册).{0,15}(?:无法核验|未核验|未能确认|未通过|尚未通过)|请确认双方选中了同一组织，?再重新读取名册/u;

export function watchMember(button, { prefix, target, endpoint }) {
  const presented = () => {
    if (!navigator.onLine || document.visibilityState !== 'visible') return false;
    for (const container of document.querySelectorAll('[data-org-section="members"]')) {
      const nodes = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
      for (let node; (node = nodes.nextNode());) {
        if (node.textContent.trim() !== target) continue;
        const label = node.parentElement;
        if (!label?.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
        const box = label.getBoundingClientRect();
        if (box.width && box.height && label.contains(document.elementFromPoint(
          box.left + box.width / 2, box.top + box.height / 2))) return true;
      }
    }
    return false;
  };
  let shown = false;
  const record = () => {
    const next = presented();
    if (next !== shown) console.timeStamp(prefix + (next ? 'shown' : 'hidden'));
    shown = next;
  };
  const original = window.fetch;
  function observe(input, init) {
    const method = init?.method ?? input?.method;
    if (method === 'POST' && new URL(input?.url ?? input, location.href).href === endpoint) {
      record();
      console.timeStamp(prefix + (shown ? 'dispatch-shown' : 'dispatch-hidden'));
    }
    return Reflect.apply(original, this, arguments);
  }
  let frame;
  const sample = () => {
    record();
    frame = requestAnimationFrame(sample);
  };
  const id = button.closest('[data-notification-id]').dataset.notificationId;
  let clicked = false;
  const click = event => {
    if (!event.isTrusted) return;
    const control = event.target.closest('button');
    if (control?.closest('[data-notification-id]')?.dataset.notificationId !== id) return;
    if (!clicked && control !== button) return;
    console.timeStamp(prefix + (clicked ? 'retry' : 'click'));
    clicked = true;
  };
  const online = () => { console.timeStamp(prefix + 'online'); record(); };
  const observer = new MutationObserver(record);
  observer.observe(document.documentElement, { attributes: true, characterData: true, childList: true, subtree: true });
  window.addEventListener('click', click, true);
  window.addEventListener('scroll', record, true);
  window.addEventListener('resize', record);
  window.addEventListener('online', online);
  window.addEventListener('offline', record);
  document.addEventListener('visibilitychange', record);
  sample();
  window.fetch = observe;
  return { stop() {
    if (window.fetch === observe) window.fetch = original;
    cancelAnimationFrame(frame);
    observer.disconnect();
    window.removeEventListener('click', click, true);
    window.removeEventListener('scroll', record, true);
    window.removeEventListener('resize', record);
    window.removeEventListener('online', online);
    window.removeEventListener('offline', record);
    document.removeEventListener('visibilitychange', record);
  } };
}
