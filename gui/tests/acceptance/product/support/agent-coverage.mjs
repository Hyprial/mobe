import assert from 'node:assert/strict';
import { openFromPlus } from '../../support/browser.mjs';
import { waitFor } from '../../support/home.mjs';
import { panel } from './agents.mjs';
import { button } from './chat.mjs';
import { fixtureFor, receipt, Unavailable } from './runtime.mjs';

const mutations = [
  'agent.create', 'agent.start', 'agent.stop', 'agent.cell.update', 'agent.destroy', 'agent.rename',
  'agent.model.configure', 'message.send', 'conversations.create', 'conversations.post',
  'user.provider.setEnabled', 'user.provider.update', 'user.provider.login', 'user.provider.logout',
  'user.provider.tools.install', 'user.provider.tools.cancel',
];

export const { fixture, connect } = fixtureFor('3330', [
  ...mutations, 'agent.destroy.preview', 'conversations.history', 'conversations.list',
  'user.provider.models', 'user.provider.impact', 'agent.list',
]);
export const field = (region, name) => region.getByRole('textbox', { name, exact: true });
export const tab = (region, name) => region.getByRole('tab', { name, exact: true }).click();
export const writes = (view, method, start = 0) => view.calls.slice(start).filter(c => c.method === method);

export async function available(item) {
  if (!await item.isVisible()) throw new Unavailable();
  return item;
}

export async function edit(page) {
  await panel(page, 'Code');
  await button(page, '编辑资料').click();
  const form = page.getByRole('region', { name: '编辑 Code', exact: true });
  await form.waitFor();
  return form;
}

export async function create(page, name) {
  await openFromPlus(page, '创建 Agent', 'agent-create');
  const form = page.getByRole('region', { name: '创建 Agent', exact: true });
  await field(form, '名字').fill(name);
  await field(form, '职责').fill('核对资料');
  await tab(form, '运行');
  return form;
}

export async function publish(form, control, before) {
  await button(form, '检查并发布').click();
  await button(form, '发布').click();
  await waitFor(async () => (await control('cell')).revision > before.revision, 'published revision');
  const after = await control('cell');
  assert.equal(after.revision, before.revision + 1);
  assert.ok(before.cellId);
  assert.equal(after.cellId, before.cellId);
  return after;
}

export function verifyChoice({ params, result }, status, cell, id, model) {
  const members = cell.members.filter(m => m.role === 'harness').map(m => m.ref);
  const entry = cell.params['cell.entry'] ?? (members.length === 1 ? members[0] : null);
  assert.ok(id && entry && members.includes(entry));
  assert.equal(params.name, id);
  assert.equal(params.member, entry);
  assert.equal(params.configuration.model, model);
  assert.equal(cell.params['cell.members']?.[entry]?.model, model);
  for (const read of [result, status]) {
    assert.equal(read.agentId, id);
    assert.equal(read.member, entry);
    assert.equal(read.cell.revision, cell.revision);
    assert.equal(read.cell.intentMatches, true);
    assert.ok(read.binding?.bindingRef && read.binding.bindingRevision > 0);
    assert.equal(read.binding.configuration.harness, 'pi');
    assert.equal(read.binding.configuration.model, model);
  }
  assert.deepEqual(result.binding, status.binding);
}

export function verifyRename({ params, result }, saved, id, name) {
  assert.ok(id && name);
  assert.equal(params.name, id);
  assert.equal(params.displayName, name);
  for (const row of [result.agent, saved]) {
    assert.equal(row.agentId, id);
    assert.equal(row.displayName, name);
  }
}

export function verifyNoResend(calls) {
  assert.deepEqual(calls.filter(c => c.method === 'message.send' || c.method === 'conversations.post'), []);
}

export function verifyRemoval(before, after, lead) {
  const refs = cell => cell.members.filter(member => member.role === 'harness').map(member => member.ref);
  assert.deepEqual(refs(before), [lead, 'review', 'backup']);
  assert.equal(before.params['cell.entry'], lead);
  assert.ok(before.params['cell.connections'].some(edge => edge.from === lead && edge.to === 'review'));
  assert.deepEqual(refs(after), ['review', 'backup']);
  assert.equal(after.params['cell.entry'], 'review');
  assert.equal(after.params['cell.members']?.[lead], undefined);
  assert.deepEqual(after.params['cell.connections'] ?? [], []);
}

export function verifyRetry(records, id) {
  const creates = records.filter(r => r.method === 'agent.create');
  assert.ok(creates[0]?.answer?.result?.created);
  const starts = records.filter(r => r.method === 'agent.start');
  assert.ok(id);
  assert.deepEqual(creates.map(r => r.answer.result.agent.agentId), [id]);
  assert.deepEqual(starts.map(r => r.params.name), [id, id]);
  assert.ok(records.indexOf(creates[0]) < records.indexOf(starts[0]));
  assert.equal(starts[0].answer.ok, false);
  assert.equal(starts[0].answer.code, 'HARNESS_CWD_MISSING');
  assert.equal(starts[1].answer.ok, true);
  assert.equal(starts[1].answer.result.running, true);
}

export function completeDirectory(calls, participant) {
  const reads = calls.filter(({ method, params: { kinds } = {} }) => method === 'conversations.list' &&
    Array.isArray(kinds) && kinds.length === 2 && kinds.includes('direct') && kinds.includes('group'));
  const start = reads.findLastIndex(c => c.params.cursor === undefined);
  if (start < 0 || !participant) return;
  const { kinds, limit } = reads[start].params;
  const rows = [];
  const seen = new Set();
  let cursor;
  for (const { params, answer } of reads.slice(start)) {
    if (params.cursor !== cursor || seen.has(cursor) || params.limit !== limit ||
        JSON.stringify(params.kinds) !== JSON.stringify(kinds)) return;
    seen.add(cursor);
    const page = answer?.result;
    if (!answer?.ok || !page?.ok || page.participant !== participant || page.recordAvailable !== true ||
        (page.pageCompleteness !== undefined && page.pageCompleteness !== 'complete') ||
        !Array.isArray(page.conversations)) return;
    rows.push(...page.conversations);
    if (page.nextCursor === null) return rows;
    if (typeof page.nextCursor !== 'string' || !page.nextCursor || !page.conversations.length) return;
    cursor = page.nextCursor;
  }
}

export function verifyDeletedChats(rows, chats, group) {
  assert.ok(rows.some(head => head.conversationId === group));
  for (const { documentId, chat } of chats) {
    assert.ok(documentId && chat);
    assert.ok(!rows.some(head => head.conversationId === documentId || head.legacyConversationId === chat));
  }
}

export function verifyLastMember(before, after, attempts) {
  assert.deepEqual(after, before);
  assert.deepEqual(after.members.filter(m => m.role === 'harness').map(m => m.ref), ['review']);
  if (!attempts.length) return;
  assert.equal(attempts.length, 1);
  const [{ params, answer }] = attempts;
  assert.equal(params.expectedRevision, before.revision);
  assert.ok(!params.members.some(m => m.role === 'harness'));
  assert.equal(answer.ok, false);
  assert.equal(answer.code, 'INVALID_ARGUMENT');
}

export function verifyCorrection(before, after, prior, current, text) {
  assert.equal(after.cellId, before.cellId);
  assert.equal(after.revision, before.revision + 1);
  assert.equal(after.params.responsibility, text);
  assert.deepEqual(after.members, before.members);
  const edges = before.params['cell.connections'];
  assert.ok(edges?.some(edge => edge.from === prior.member && edge.to === 'review' && edge.on === 'done'));
  assert.deepEqual(after.params['cell.connections'], edges);
  assert.ok(prior.binding?.bindingRef);
  assert.equal(current.agentId, prior.agentId);
  assert.equal(current.member, prior.member);
  assert.deepEqual(current.binding, prior.binding);
}

export function keyForLabel(keys, label) {
  const matches = keys.filter(({ keyId }) => keyId && (keyId === label ||
    (keyId.length > 8 && keyId.slice(0, 3) + '…' + keyId.slice(-4) === label)));
  if (matches.length !== 1) throw new Unavailable();
  return matches[0].keyId;
}

export function verifyAgentSend(call, agent, current, actor, chat) {
  assert.ok(agent.agentId && agent.uri && actor && chat.sent && chat.chat);
  assert.equal(current.agentId, agent.agentId);
  assert.equal(current.uri, agent.uri);
  const { params, answer } = call;
  assert.deepEqual(params.to, [agent.uri]);
  assert.ok(params.idempotencyKey && answer?.ok && answer.result.ok);
  const result = answer.result;
  assert.equal(result.actingPrincipal, actor);
  assert.equal(result.operationId, params.idempotencyKey);
  assert.equal(result.conversationId, chat.chat);
  assert.equal(result.messageId, chat.sent);
  assert.equal(result.deliveries.length, 1);
  const [delivery] = result.deliveries;
  assert.equal(delivery.accepted, true);
  assert.equal(delivery.target, agent.uri);
  assert.equal(delivery.messageId, chat.sent);
}

export function hasExchange(calls, chat, uri, actor) {
  let found = false;
  for (const { method, params, answer } of calls) {
    if (method !== 'conversations.history' || params.conversationId !== chat.documentId || !answer?.ok) continue;
    const page = answer.result;
    if (!page?.ok || page.recordAvailable !== true || page.pageCompleteness !== 'complete') continue;
    assert.equal(page.conversationId, chat.documentId);
    assert.equal(page.legacyConversationId, chat.chat);
    const question = page.entries.find(row => row.messageId === chat.sent);
    const reply = page.entries.find(row => row.messageId === chat.id);
    if (question) {
      assert.equal(question.conversationId, chat.chat);
      assert.equal(question.from, actor);
      assert.equal(question.to, uri);
    }
    if (reply) {
      assert.equal(reply.conversationId, chat.chat);
      assert.equal(reply.from, uri);
      assert.equal(reply.to, actor);
      assert.equal(reply.message.trim(), chat.expected);
      if (reply.replyTo) assert.equal(reply.replyTo.messageId, chat.sent);
    }
    if (question && reply) found = true;
  }
  return found;
}

export async function waitSharedAgent(control, org, agent, timeout) {
  let directories;
  let complete = false;
  try {
    await waitEvidence(async () => {
      complete = false;
      directories = await control('directory');
      complete = directories.length === 2 && directories.every(directory =>
        directory.orgDirectoryStatus?.[org] === 'ok' && Array.isArray(directory.targets));
      return complete && directories.every(directory => orgRoster(directory, org).some(row =>
        row.targetUri === agent.uri && row.agentId === agent.agentId));
    }, 'same Agent in both shared directories', timeout);
  } catch (error) {
    if (complete && error instanceof Unavailable) assert.fail('Agent missing from a complete shared roster');
    throw error;
  }
  return directories;
}

export function verifyCancelledHistory(history, chat) {
  if (!history?.ok || history.recordAvailable !== true || history.pageCompleteness !== 'complete' ||
      history.nextCursor !== null || history.nextOlderCursor != null || !Array.isArray(history.entries)) {
    throw new Unavailable();
  }
  assert.equal(history.conversationId, chat.documentId);
  assert.equal(history.legacyConversationId, chat.chat);
  for (const id of [chat.sent, chat.id]) {
    const row = history.entries.find(entry => entry.messageId === id);
    assert.equal(row?.message.trim(), chat.expected);
  }
}

export function disabledOutcome(calls, target) {
  const { documentId, chat, sent, agentId, uri, actor } = target;
  if (!documentId || !chat || !sent || !agentId || !uri || !actor) return;
  let failure;
  for (const { method, params, answer } of calls) {
    if (method !== 'conversations.history' || params.conversationId !== documentId || !answer?.ok) continue;
    const result = answer.result;
    if (!result?.ok || result.conversationId !== documentId || result.legacyConversationId !== chat) continue;
    for (const row of result.entries) {
      assert.notEqual(row.replyTo?.messageId, sent, 'The original question has a reply');
      if (row.messageId !== sent || row.conversationId !== chat) continue;
      assert.ok(!row.states?.some(item => item.state === 'replied'), 'The original question was answered');
      if (row.to !== uri || row.from !== actor) continue;
      failure = result.recordAvailable && result.pageCompleteness === 'complete' && result.nextCursor === null &&
        row.executionFailure?.reason === 'provider-disabled' ? row.executionFailure : undefined;
    }
  }
  return failure;
}

export function orgRoster(directory, org) {
  if (!org || directory?.orgDirectoryStatus?.[org] !== 'ok' || !Array.isArray(directory.targets)) {
    throw new Unavailable();
  }
  return directory.targets.filter(row => row.orgs?.includes(org) && row.agentId && row.deliverable);
}

export function checkOrgChange(cancelled, active, from, to) {
  assert.ok(from && to && from !== to);
  assert.equal(active, cancelled ? from : to);
}

function keyReadReady(reads, provider, keyId) {
  for (const { params } of reads) {
    if (params.provider) assert.equal(params.provider, provider);
    if (params.keyId) assert.equal(params.keyId, keyId);
  }
  const matching = reads.filter(({ params }) => params.provider === provider && params.keyId === keyId);
  if (!matching.length) return false;
  assert.equal(matching.length, 1);
  if (!matching[0].answer) return false;
  assert.equal(matching[0].answer.ok, true);
  return true;
}

export function checkKeyRead(reads, provider, keyId) {
  if (!keyReadReady(reads, provider, keyId)) throw new Unavailable();
}

export async function waitEvidence(predicate, label, timeout) {
  try {
    await waitFor(predicate, label, timeout);
  } catch (error) {
    if (error.message === 'timed out waiting for ' + label) throw new Unavailable(label);
    throw error;
  }
}

export async function reviewDisable(view, item, target, inspect) {
  const since = view.calls.length;
  const dialog = view.page.getByRole('dialog', { name: '停用前核对影响', exact: true });
  await item.click();
  await dialog.waitFor();
  try {
    const { params, result } = await receipt(view.calls, 'user.provider.impact', since);
    assert.deepEqual(params, { ...target, action: 'disable' });
    for (const [field, value] of Object.entries(params)) assert.equal(result[field], value);
    assert.equal(result.keyId, target.keyId);
    assert.equal(result.accountId, undefined);
    assert.equal(result.change, 'write');
    assert.match(result.impactVersion, /^[a-f0-9]{64}$/);
    verifyReadOnly(view.calls.slice(since));
    if (inspect) {
      await inspect(dialog, result);
      return;
    }
    assert.equal(result.refusal, undefined);
    await button(dialog, '确认停用').click();
    const write = await receipt(view.calls, 'user.provider.setEnabled', since);
    assert.deepEqual(write.params, { ...target, enabled: false, impactVersion: result.impactVersion });
    return write.params;
  } finally {
    if (inspect) {
      await button(dialog, '取消').click();
      await dialog.waitFor({ state: 'hidden' });
      verifyReadOnly(view.calls.slice(since));
    }
  }
}

export function verifyReadOnly(calls) {
  assert.deepEqual(calls.filter(c => mutations.includes(c.method)).map(c => c.method), []);
}

export async function recheckDisabled(calls, target, failure, click, timeout) {
  const start = calls.length;
  try {
    await click();
    await waitEvidence(() => {
      const observed = disabledOutcome(calls.slice(start), target);
      if (!observed) return false;
      assert.deepEqual(observed, failure);
      return true;
    }, 'original execution read', timeout);
  } finally {
    verifyReadOnly(calls.slice(start));
  }
}

export async function monitorOriginal(calls, since, target, failure, operation) {
  if (!target) throw new Unavailable();
  const inspect = () => {
    const observed = disabledOutcome(calls.slice(since), target);
    if (observed && failure) assert.deepEqual(observed, failure);
    return observed;
  };
  if (!inspect() || !failure) throw new Unavailable();
  let final;
  try {
    await operation(inspect);
  } finally {
    final = inspect();
  }
  if (!final) throw new Unavailable();
}

export async function waitKeyResult(view, start, provider, keyId, ready, timeout) {
  const reads = () => writes(view, 'user.provider.models', start);
  const label = 'credential check result';
  try {
    await waitFor(async () => {
      keyReadReady(reads(), provider, keyId);
      const visible = await ready();
      return keyReadReady(reads(), provider, keyId) && visible;
    }, label, timeout);
  } catch (error) {
    if (error.message !== 'timed out waiting for ' + label) throw error;
    checkKeyRead(reads(), provider, keyId);
    if (!await ready()) throw error;
  }
  checkKeyRead(reads(), provider, keyId);
}

export async function verifiedSwitch({ page, calls }, select, expected) {
  await select();
  await button(page, '当前组织，点击切换').click();
  const chosen = page.locator('[data-org]:has([aria-current="true"])');
  assert.equal(await chosen.getAttribute('data-org'), expected);
  await page.keyboard.press('Escape');
  return calls.length;
}

export async function cancelledChats(list, chats, control) {
  let directory;
  await waitEvidence(() => {
    directory = list();
    return directory;
  }, 'complete directory after cancellation');
  for (const chat of chats) {
    assert.ok(directory.some(head => head.conversationId === chat.documentId && head.legacyConversationId === chat.chat));
  }
  for (const chat of chats) {
    const history = await control('history:' + chat.documentId);
    verifyCancelledHistory(history, chat);
  }
}
