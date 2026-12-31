import assert from 'node:assert/strict';
import { test } from 'vitest';
import { approvedStart, savedWorkspace, stoppedGuide } from './workspace-start.mjs';

const agent = {
  agentId: 'a.id', actor: 'local', uri: 'agent:owner:device:a.id', createdAtMs: 399,
  cwd: '/old', status: 'offline', harness: null, lastSessionId: null,
};
const directory = '/other';
const expectedAgent = { actor: agent.actor, uri: agent.uri, createdAtMs: agent.createdAtMs };
const request = {
  name: agent.agentId, expectedAgent, cwd: directory, harness: 'pi', expectedStopped: true,
  expectedCwd: agent.cwd, approve: true,
};
const receipt = {
  schemaVersion: 1, method: 'agent.start', ok: true, dispatch: 'dispatched', requestId: 'r',
  result: { ok: true, accepted: true, running: true, sessionRef: 'selected' },
};

test('only the approved cold start for this Agent and the originally stored directory counts', () => {
  const accepts = (params, body = receipt) => approvedStart(agent, directory, params, body);
  assert.equal(accepts(request), true);
  for (const [key, value] of Object.entries({
    name: agent.actor, cwd: agent.cwd, harness: 'codex', expectedStopped: false,
    expectedCwd: directory, approve: false, sessionRef: 'another', expectedAgent: null,
  })) assert.equal(accepts({ ...request, [key]: value }), false, key);
  for (const key of Object.keys(expectedAgent)) {
    assert.equal(accepts({ ...request, expectedAgent: { ...expectedAgent, [key]: null } }), false, key);
  }
  for (const key of Object.keys(request)) assert.equal(accepts({ ...request, [key]: undefined }), false, key);
  for (const [key, value] of Object.entries({
    schemaVersion: 0, method: 'agent.stop', ok: false, dispatch: 'unknown', requestId: '', result: null,
  })) assert.equal(accepts(request, { ...receipt, [key]: value }), false, key);
  for (const key of ['ok', 'accepted', 'running', 'sessionRef']) {
    assert.equal(accepts(request, { ...receipt, result: { ...receipt.result, [key]: false } }), false, key);
  }
});

test('the original Agent alone must have changed directories and actually run Pi', () => {
  const row = { ...agent, status: 'online', harness: 'pi', cwd: directory, lastSessionId: 'selected' };
  const read = (...rows) => savedWorkspace(agent, directory, rows, true);
  assert.equal(read(row), true);
  assert.equal(read(), false);
  assert.equal(read(row, row), false);
  assert.equal(read(row, { ...agent, agentId: 'a.other' }), false);
  for (const key of ['actor', 'uri', 'agentId', 'createdAtMs', 'cwd', 'status', 'harness', 'lastSessionId']) {
    assert.equal(read({ ...row, [key]: undefined }), false, key);
  }
  assert.equal(savedWorkspace(agent, directory, [row], false), false);
  assert.equal(savedWorkspace(agent, directory, [{ ...agent, cwd: directory }], false), true);
  assert.equal(savedWorkspace(agent, directory, [{ ...agent, cwd: directory, status: 'unknown' }], false), false);
});

test('read-only guidance names the stop prerequisite, not the running state alone', () => {
  for (const text of ['运行中，请先停止 Agent 再修改工作目录。', '停止后可修改工作目录', 'Agent 运行中，工作目录只读。请先停止 Agent 后再修改。']) {
    assert.equal(stoppedGuide(text), true);
  }
  for (const text of ['运行中', '只读', '停止', '工作目录', '运行中，可编辑工作目录', '停止失败', '工作目录，先停止后仍无法修改', '运行中，请先停止 Agent 再修改模型。', '目录只读，请先停止后修改网关']) {
    assert.equal(stoppedGuide(text), false);
  }
});
