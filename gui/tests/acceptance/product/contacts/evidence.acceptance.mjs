import assert from 'node:assert/strict';
import test from 'node:test';
import { assertProfile, assertSendAccess, assertUnchanged, available, contactProfileText, sendLabel } from './evidence.mjs';

const left = { uri: 'agent-a', id: 'a', account: 'owner-a', duty: '整理资料' };
const right = { uri: 'agent-b', id: 'b', account: 'owner-b', duty: '安排会议' };

test('a matching name alone cannot stand in for the target address, Agent ID and organization', () => {
  const row = { targetUri: left.uri, agentId: left.id, orgs: ['alpha'], deliverable: true, displayName: 'shared-desk' };
  assert.ok(available([row], left, 'alpha'));
  for (const changed of [{ targetUri: right.uri }, { agentId: right.id }, { orgs: ['beta'] },
    { deliverable: false }, { displayName: 'different' }]) {
    assert.equal(available([{ ...row, ...changed }], left, 'alpha'), false);
  }
  assert.equal(available([row, row], left, 'alpha'), false);
});

test('a read-only profile must identify one exact provider, organization, duty and usage', () => {
  const verify = text => assertProfile(text, left, [left, right], '测试组织');
  const profile = '所属账号 owner-a\n测试组织\n职责 整理资料\n使用权限 可使用';
  verify(profile);
  for (const invalid of [profile.replace('owner-a', 'owner-aa'), profile.replace('测试组织', '另一组织'),
    profile.replace('整理资料', '安排会议'), profile.replace('使用权限 可使用', ''),
    profile.replace('可使用', '不可使用'), profile + '\nowner-b', profile + '\n安排会议', profile + '\n编辑资料']) {
    assert.throws(() => verify(invalid), assert.AssertionError);
  }
});

test('a denied permission cannot be mistaken for a positive substring', () => {
  const verify = usage => assertProfile('所属账号 owner-a\n测试组织\n职责 整理资料\n使用权限：' + usage,
    left, [left, right], '测试组织');
  for (const granted of ['可使用', '允许使用', '可发消息', '可调用', '有权使用']) verify(granted);
  for (const denied of ['不允许使用', '不可发消息', '不可调用', '未获允许使用', '没有权使用', '暂不 允许使用',
    '可使用\n已停用', '已不可调用\n可发消息']) {
    assert.throws(() => verify(denied), assert.AssertionError);
  }
});

const local = { uri: 'agent-local', account: 'owner-local' };
const retained = { summary: left.account, enabled: 1 };
const access = (...rows) => assertSendAccess(rows, { left, right, peers: [left, local, right] });

test('each still enabled namesake needs a unique retained or verified local identity', () => {
  access(retained);
  access(retained, { summary: local.account, enabled: 1 }, { summary: right.account, enabled: 0 });
  access(retained, { summary: 'Agent', enabled: 1, localPanel: true });
  for (const unsafe of [{ summary: 'Agent', enabled: 1 }, { summary: 'owner-aa', enabled: 1 },
    { summary: 'owner-local owner-b', enabled: 1 }, { summary: 'owner-local', enabled: 2 }, retained]) {
    assert.throws(() => access(retained, unsafe), assert.AssertionError);
  }
  assert.throws(() => access({ summary: left.account, enabled: 0 }), assert.AssertionError);
});

test('an enabled send button remains unsafe when the departed row adds a warning to its label', () => {
  for (const label of ['给 shared-desk 发消息', '给 shared-desk 发消息 · 地址未确认', '发消息', '发送消息']) {
    assert.throws(() => access(retained, { summary: right.account, enabled: Number(sendLabel.test(label)) }),
      assert.AssertionError);
  }
});

test('opening profiles must not send, grant access or create a direct conversation', () => {
  const initial = [['first', 'agent-a', 'previous', 1]];
  assertUnchanged(['targets', 'agent.list'], initial, initial);
  for (const method of ['message.send', 'conversations.post', 'conversations.create', 'agent.cell.update',
    'service.grant', 'agent.org.add', 'agent.org.remove']) {
    assert.throws(() => assertUnchanged([method], initial, initial), assert.AssertionError);
  }
  for (const changed of [[], [['first', 'agent-a', 'new', 2]], [...initial, ['second', 'agent-b', null, 0]]]) {
    assert.throws(() => assertUnchanged([], initial, changed), assert.AssertionError);
  }
});

function details(initial, loaded, missing) {
  let text = initial;
  const panel = {
    innerText: async () => text,
    getByText: needle => ({ first: () => needle }),
  };
  const visible = async needle => {
    text = loaded;
    return needle !== missing;
  };
  return contactProfileText(panel, 'Kai', /@first/, /@second/, visible);
}

test('reads the displayed identity again after both title and account are visible', async () => {
  const full = 'Kai @first team';
  assert.equal(await details('联系人', full), full);
  assert.equal(await details(full, full, 'Kai'), '');
});

test('a conflicting first or last identity remains a failure', async () => {
  const full = 'Kai @first team';
  assert.equal(await details('@second', full), '');
  assert.equal(await details(full, full + ' @second'), '');
});
