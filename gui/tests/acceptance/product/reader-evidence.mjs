/** A successful local check cannot establish a different member's access. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { membershipRefusal } from './paired-membership.mjs';

function opacity(value) {
  const match = value.match(/^rgba\(.+,\s*([\d.]+)\)$/);
  if (match) return Number(match[1]);
  return /^[\d.]+$/.test(value) ? Number(value) : NaN;
}

export function flashCount(animations) {
  const effects = animations.filter(a => a.target);
  if (effects.length !== 1) return 0;
  const [{ frames, active, duration, repeats, offsets, finished }] = effects;
  const levels = frames.map(opacity);
  if (!active || !finished || !Number.isFinite(duration) || duration <= 0 ||
      !Number.isSafeInteger(repeats) || repeats < 1 ||
      levels[0] !== 0 || levels.at(-1) !== 0 || !levels.every(v => v >= 0 && v < 1) ||
      offsets.length !== levels.length || offsets[0] !== 0 || offsets.at(-1) !== 1 ||
      !offsets.every((at, i) => !i || at > offsets[i - 1])) return 0;
  return levels.filter((level, i) => level > 0 && levels[i - 1] === 0).length * repeats;
}

export function observedFlashes({ samples, single, ended, gone, baseline, after }) {
  if (after?.length !== 2 || !after.every(surface => surface === null || (baseline && surface === baseline))) return 0;
  if (!single || !ended || !gone || !samples.length) return 0;
  let previous = -1;
  let peak = 0;
  for (const { at, level, visible } of samples) {
    if (!visible || !Number.isFinite(at) || at <= previous || !Number.isFinite(level) || level < 0 || level >= 1) return 0;
    peak = Math.max(peak, level);
    previous = at;
  }
  if (peak < .02 || samples[0].level > peak / 5 || samples.at(-1).level > peak / 10) return 0;
  let count = 0;
  let lit = false;
  for (const { level } of samples) {
    if (level >= peak / 2) lit = true;
    if (lit && level <= peak / 10) {
      count++;
      lit = false;
    }
  }
  return count;
}

export function unreadPageIds(events, state, limit) {
  const ids = events.map(event => event.id);
  assert.equal(new Set(ids).size, ids.length);
  assert.deepEqual(state.map(([id]) => id), ids);
  assert.ok(state.every(([, flag]) => typeof flag === 'boolean'));
  const unread = state.filter(([, flag]) => flag).map(([id]) => id);
  assert.ok(unread.length > limit);
  const tail = state.slice(ids.indexOf(unread[limit - 1]) + 1);
  assert.ok(tail.some(([, flag]) => !flag));
  assert.ok(tail.some(([, flag]) => flag));
  return unread;
}

export function oldNoticeEvidence({ unique, visible, disabled, clicked, observed }) {
  if (!unique || !visible) return null;
  if (disabled === true && clicked === false) return 'disabled';
  if (disabled === false && clicked === true && observed === true) return 'opened';
  return null;
}

export function readerExposure(post, extra) {
  const texts = [post.message, ...extra].filter(Boolean);
  let exposed = false;
  function observe(method, params, body) {
    const result = body?.result;
    if (!result || exposed) return;
    const scoped = params?.conversationId === post.conversationId;
    if (method === 'feed.blocks.replies.list' && scoped && result.replies?.length) exposed = true;
    const rows = [result.item, ...[result.items, result.replies, result.entries].filter(Array.isArray).flat()];
    if (method === 'feed.blocks.ref.resolve') rows.push(result);
    exposed ||= rows.some(row => row && (row.conversationId === post.conversationId || row.blockId === post.blockId ||
      row.messageId === post.blockId || row.replyTo?.messageId === post.blockId ||
      texts.some(text => row.message?.includes(text) || row.replyTo?.excerpt?.includes(text))));
  }
  return { observe, exposed: () => exposed };
}

export function readerReload(group, org, read) {
  const params = read?.params;
  const body = read?.body;
  const result = body?.result;
  if (!group || read?.main !== true || read.status !== 200 || body?.ok !== true || !params ||
      body.method !== read.method || body.schemaVersion !== 1 || body.dispatch !== 'dispatched' ||
      typeof body.requestId !== 'string' || !body.requestId.trim() || body.code !== undefined ||
      !['feed.blocks.list', 'feed.blocks.recover'].includes(read.method) ||
      (params.org !== undefined && params.org !== org) || (params.list !== undefined && params.list !== 'all') ||
      params.cursor !== undefined || params.tag !== undefined || params.conversationId !== undefined ||
      params.blockId !== undefined || !Array.isArray(result?.items) || result.nextCursor !== null ||
      result.items.some(row => !row?.conversationId || !row.blockId || row.conversationId === group)) return null;
  if (read.method === 'feed.blocks.recover') {
    if (!['unpaired', 'complete'].includes(result.state) || typeof result.ticket !== 'string' || !result.ticket.trim() ||
        (params.ticket !== undefined && params.ticket !== result.ticket) ||
        result.total !== (result.state === 'unpaired' ? null : result.items.length)) return null;
    if (result.state === 'unpaired' && !result.items.length) return 'local';
  } else if (result.partial || params.ticket !== undefined || result.total !== result.items.length) return null;
  return result.items.length ? 'list' : 'empty';
}

export function reloadEntry(state) {
  if (!state || !['ready', 'empty'].includes(state.status) || state.errors !== 0) return null;
  if (state.rows === 0) return 'removed';
  if (state.status !== 'ready' || state.rows !== 1 || state.buttons !== 1 || state.visible !== true) return null;
  if (state.enabled === false) return 'disabled';
  return state.enabled === true ? 'open' : null;
}

export function reloadDirectory(group, params, response) {
  const result = response?.result;
  if (!group || params?.cursor !== undefined || !Array.isArray(params?.kinds) ||
      !params.kinds.includes('group') || !params.kinds.every(kind => ['direct', 'group'].includes(kind)) ||
      response?.ok !== true || result?.ok !== true || result.recordAvailable === false ||
      result.nextCursor !== null || !Array.isArray(result.conversations) ||
      !result.conversations.every(row => typeof row?.conversationId === 'string' && row.conversationId)) return null;
  return result.conversations.some(row => row.conversationId === group) ? 'listed' : 'absent';
}

export function reopenedState(history, selected, status) {
  if (history.includes('exposed')) return 'exposed';
  if (history.at(-1) === 'denied') return 'denied';
  return history.at(-1) === 'read' && selected && ['empty', 'ready'].includes(status) ? 'read' : null;
}

export function reloadRead(group, requested, response, messages = [], status) {
  if (!group || requested !== group) return null;
  if (membershipRefusal(status, response, 'conversations.history', group, 'removed')) return 'denied';
  const result = response?.result;
  if (response?.ok !== true || result?.ok !== true || result.conversationId !== group) return null;
  if (Array.isArray(result.entries) && result.entries.some(row => messages.some(m =>
    row?.messageId === m.id || row?.replyTo?.messageId === m.id || row?.message?.includes(m.text)))) return 'exposed';
  if (result.recordAvailable === false || result.pageCompleteness !== 'complete' ||
      !Array.isArray(result.entries) || !result.entries.every(row => row?.conversationId === group)) return null;
  return 'read';
}

export async function observeClick(page, control, started) {
  const marker = randomUUID();
  const signal = message => {
    if (message.type() === 'debug' && message.text() === marker) started();
  };
  page.on('console', signal);
  try {
    await control.evaluate((button, id) => {
      button.addEventListener('click', () => console.debug(id), { capture: true, once: true });
    }, marker);
    await control.click();
  } finally {
    page.off('console', signal);
  }
}

export function memberRoster(result, space) {
  if (!space || result?.identityError || !Array.isArray(result?.members)) return null;
  const names = [];
  for (const row of result.members) {
    if (row?.space_id !== space || typeof row.user !== 'string') return null;
    const name = row.user.replace(/^user:/, '');
    if (!name.trim() || name !== name.trim()) return null;
    names.push(name);
  }
  return new Set(names).size === names.length ? names.sort() : null;
}

export function noticeRead(target, method, params, body) {
  if (!target.org || !target.space || body?.ok !== true) return null;
  const result = body.result;
  if (method === 'orgfs.members' && target.peer && params?.spaceId === target.space) {
    const names = memberRoster(result, target.space);
    if (!names?.includes(target.peer)) return null;
    if (target.excluded?.some(name => names.includes(name))) return null;
    if (target.roster !== undefined && (!Array.isArray(target.roster) || names.length !== target.roster.length ||
        !names.every((name, index) => name === target.roster[index]))) return null;
    return 'member';
  }
  if (method === 'org.list' && target.peer === null && Array.isArray(result?.orgs) &&
      result.orgs.every(row => typeof row?.org === 'string' && row.org && row.org !== target.org &&
        typeof row.spaceId === 'string' && row.spaceId && row.spaceId !== target.space)) return 'refused';
  return null;
}

export function noticeSurface(expected) {
  const toast = '.toast-host[role="status"] .toast .toast-text';
  return [...document.querySelectorAll(
    '[data-page="org"] [data-org-section="members"], [role="alert"], [data-page="org"], ' + toast
  )].filter(node => node.checkVisibility({ opacityProperty: true, visibilityProperty: true }))
    .map(node => {
      const text = node.innerText.trim();
      const member = node.matches('[data-org-section="members"]') && Boolean(expected) &&
        [...node.querySelectorAll('*')].some(child => [...child.childNodes].some(part =>
          part.nodeType === Node.TEXT_NODE && part.textContent.trim().replace(/^user:/, '') === expected) &&
          child.checkVisibility({ opacityProperty: true, visibilityProperty: true }));
      const refused = !expected && (node.matches('[role="alert"], ' + toast)
        ? text === '暂时无法打开成员名册，请检查网络和组织访问权限。'
        : node.matches('[data-page="org"]') && text.split('\n').includes('这个组织不在你的组织列表里'));
      return { node, text, member, refused };
    });
}

export function freshNoticeResult([before, after, proof]) {
  return after.some(({ node, text, member, refused }) => text &&
    ((member === true && proof === 'member') || (refused === true && proof === 'refused')) &&
    !before.some(old => old.node === node && old.text === text));
}

export function chatCleared(messages, { rows, highlights, quotes, text }) {
  const references = new Set([...rows, ...highlights, ...quotes]);
  return messages.length > 0 && messages.every(({ id, text: original }) =>
    Boolean(id && original) && !references.has(id) && !text.includes(original));
}

export function selectedGroup(ids, expected) {
  return Boolean(expected) && ids.length === 1 && ids[0] === expected;
}

export function readInterval(trace, start, items, target) {
  if (!Number.isFinite(start) || !Array.isArray(items) || items.length !== 1 ||
      !target?.conversationId || !target.blockId || items[0]?.conversationId !== target.conversationId ||
      items[0]?.blockId !== target.blockId) return null;
  let since = null;
  let last = 0;
  for (const { at, focused, visible, online, clear, full } of trace) {
    if (!Number.isFinite(at) || at < last) return null;
    if (at > start) break;
    last = at;
    if (focused && visible && online && clear && full) since ??= at;
    else since = null;
  }
  return since === null ? null : start - since;
}

export function sameSource(a, b) {
  return ['org', 'conversationId', 'blockId', 'message', 'ref'].every(key =>
    typeof a?.[key] === 'string' && a[key].trim() && a[key] === b?.[key]);
}

export async function applyReaderEvidence(result, mode, check, block) {
  const shared = result?.stage === 'reader-access' && result.mode === mode;
  const before = shared ? result.before : null;
  const steps = ['reply', 'link'].includes(mode) ? ['outcome'] : [];
  const missing = 'Both accounts need the same readable post in the original organization';
  if (mode === 'reply') {
    const sent = shared ? result.sent : null;
    if (typeof sent !== 'boolean') block('action', missing);
    else await check('action', async () => assert.equal(sent, true));
    if (sent !== true) {
      block('outcome', 'No confirmed reply by the second participant');
      return block('recovery', 'No confirmed reply to check after removal');
    }
  }
  for (const step of steps) {
    if (typeof before !== 'boolean') block(step, missing);
    else await check(step, async () => assert.equal(before, true));
  }
  if (before === false && !steps.length) {
    return check('recovery', async () => assert.fail('Could not reopen the readable post before removal'));
  }
  if (before !== true) return block('recovery', missing);
  if (result.removed === false || result.hidden === false) {
    return check('recovery', async () => assert.fail('Invalid membership transition or content retained after removal'));
  }
  if (result.removed !== true || result.hidden !== true) {
    return block('recovery', 'Unconfirmed removal or missing post-removal observation');
  }
  if (mode === 'comment' || mode === 'retry') {
    return block('recovery', 'Read and write access ended together. No separate speak-only restriction was established.');
  }
  return check('recovery', async () => assert.ok(result.removed && result.hidden));
}
