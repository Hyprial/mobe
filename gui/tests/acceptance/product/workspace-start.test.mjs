import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { test, vi } from 'vitest';
import { withWorkerModel } from './chat-worker.mjs';
import { approvedStart, savedWorkspace, startInWorkspace, stoppedGuide, workspaceGuidance } from './workspace-start.mjs';

vi.mock('./chat-worker.mjs', () => ({ withWorkerModel: vi.fn() }));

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

for (const text of [
  '停止 Agent 后可修改工作目录。',
  '停止后就能修改工作目录。', '工作目录只读。若要更改工作目录，请先停止 Agent。',
  '运行中不可以直接编辑路径。请先停止 Agent 后修改。',
  '运行时不允许修改工作目录，停止后可直接修改。',
  '运行中未允许修改工作目录，请先停止后修改。',
  '运行时无权修改路径，停止后可调整。',
  '运行中不能修改工作目录，请先停止 Agent 后再修改。',
  '运行中不可直接修改工作目录，请先停止 Agent 后更改当前目录。',
  '工作目录只读，请先停止 Agent，再选择新目录。',
  '工作目录只读，请先停止 Agent 后更改当前目录。',
  '运行中不可编辑路径。请先停止后选择新路径。',
  'Agent 运行时无法修改目录，停止运行后可以调整工作目录。',
  '若要更改工作目录，请先停止 Agent。',
  '运行中禁止修改工作目录，停止后即可编辑。',
]) test('recognises the stop prerequisite in ' + text, () => assert.equal(stoppedGuide(text), true));

for (const text of [
  '工作目录只读。无需先停止 Agent 即可修改目录。',
  '工作目录只读。请先停止 Agent，停止后仍不能修改目录。',
  '工作目录不可修改，停止后也无法编辑。',
  '无法先停止 Agent 再修改工作目录。',
  '工作目录只读，请先停止后修改当前模型。',
  '运行中可以直接修改工作目录，请先停止后修改。',
  '运行中仍可修改工作目录，请先停止后修改。',
  '运行中可以修改工作目录，请先停止后修改。',
  '运行中能编辑目录，先停止再修改路径。',
  '运行时支持调整当前路径，先停止再修改。',
  '运行中可直接编辑工作目录，请先停止后更改路径。',
  '工作目录只读。请先停止 Agent 后再修改网关地址。',
  ...['不允许', '未允许', '不得', '无权', '不许', '不准', '未授权', '没有权限', '不应'].map(denied => '停止后' + denied + '修改工作目录。'),
  '停止失败后可以修改工作目录。',
  '运行中，先停止 Agent 后可以修改工作目录名称。',
  '工作目录只读，请先停止后修改路径别名。',
]) test('does not present contradictory directions as a guide in ' + text, () => assert.equal(stoppedGuide(text), false));

for (const [at, expected] of [
  ['invalid worker', 'FBB'], ['missing worker', 'BBB'], ['not created', 'FBB'],
  ['missing cell', 'FBB'], ['model rejected', 'FBB'], ['different binding', 'FBB'],
  ['daemon failure', 'FBB'], ['IPC closed', 'BBB'],
]) test('workspace preparation retains a verdict for ' + at, async () => {
  const root = await mkdtemp(join(tmpdir(), 'workspace-start-'));
  const phases = ['action', 'outcome', 'recovery'];
  const results = new Map(phases.map(step => [step, 'P']));
  const block = step => {
    if (results.get(step) !== 'F') results.set(step, 'B');
  };
  const check = async (step, verify) => {
    try {
      await verify();
      return true;
    } catch (error) {
      if (!(error instanceof assert.AssertionError)) throw error;
      results.set(step, 'F');
      return false;
    }
  };
  const ipc = async (method, payload) => {
    if (at === 'daemon failure') throw new Error('{"code":"DAEMON_ERROR"}');
    if (at === 'IPC closed') throw new Error('IPC agent.create closed before response');
    if (method === 'agent.create') return {
      created: at !== 'not created', agent: { ...agent, actor: payload.name, cwd: payload.cwd },
    };
    if (method === 'agent.model.status') return at === 'missing cell' ? {} :
      { cell: { revision: 1 }, binding: { configuration: { harness: 'other' } } };
    if (method === 'agent.model.configure') return { ok: at !== 'model rejected', agentId: agent.agentId };
    throw new Error('unexpected call ' + method);
  };
  withWorkerModel.mockImplementationOnce(async (name, stop, visit) => {
    if (at === 'missing worker') return phases.forEach(stop);
    if (at === 'invalid worker') assert.fail('model fixture did not start');
    return visit({ root, ipc });
  });
  try {
    await startInWorkspace({ check, block });
    assert.equal([...results.values()].join(''), expected);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

for (const text of [
  '不要修改工作目录，请先停止 Agent。', '不用停止后修改工作目录。', '不需要修改工作目录，请先停止 Agent。',
  '停止后请勿修改工作目录。', '停止后勿编辑路径。', '请先停止 Agent 后不要选择新路径。',
  '工作目录只读。请先停止 Agent，再禁止更改当前目录。', '停止后不再支持修改工作目录。',
  '停止后请避免修改目录。', '停止后不建议更改工作目录。', '停止后请勿直接切换工作目录。',
  '停止后请关闭窗口。可修改工作目录。', '停止后可修改模型。修改工作目录。',
  '停止后可修改工作目录，但请勿修改工作目录。', '工作目录只读，请先停止 Agent 后不要再修改。',
  '工作目录只读，请先停止 Agent。此时请修改。', '停止后请先联系管理员，再修改工作目录。',
]) test('a prohibition or an unrelated sentence does not offer a workspace change: ' + text,
  () => assert.equal(stoppedGuide(text), false));

for (const text of [
  '不需要先停止即可修改工作目录。', '无需等待停止后即可修改工作目录。',
  '不必等到停止后即可修改工作目录。', '不需要先停止 Agent 即可修改工作目录。',
  '工作目录只读。无需等待 Agent 停止后修改工作目录。', '没有必要先停止 Agent 就能修改工作目录。',
  '未停止 Agent 之后即可修改工作目录。', '不建议先停止 Agent 再修改工作目录。',
  '运行时可立即更改当前路径，停止后可编辑工作目录。', '无需停止。请先停止 Agent 后再修改工作目录。',
  '停止后才不能修改工作目录。', '停止后仍不允许修改工作目录。', '停止后并非可以修改工作目录。',
  '如果不想修改工作目录，请先停止 Agent。', '不需等到停止之后才能修改工作目录。',
]) test('the stop requirement cannot be negated: ' + text, () => assert.equal(stoppedGuide(text), false));

for (const text of [
  '停止后才能修改工作目录。', '停止后能修改工作目录。', '停止后仍可修改工作目录。',
  '停止后可再修改工作目录。', '如果要修改工作目录，请先停止 Agent。',
  '请先停止 Agent，然后修改工作目录。', '停止 Agent 之后修改工作目录。',
  '请先停止 Agent；然后再调整当前目录。', '停止后可修改工作目录。无需停止其他服务。',
  'Agent 运行中，工作目录只读。请先停止 Agent 后再修改。', '只有停止 Agent 之后才可以修改路径。',
]) test('a workspace change explicitly requires stopping: ' + text, () => assert.equal(stoppedGuide(text), true));

for (const contradiction of [
  '无需停止 Agent。', '无需停止。', '不需要先停止当前 Agent。', '不必再停止本机 Agent！',
  '本 Agent 不用停止。', '无须等待 Agent 停止。', '不要停止当前 Agent。', '没有必要停止 Agent。',
  '其他服务不用停止，当前 Agent 也无需停止。', '请勿停止 Agent。', '禁止停止当前 Agent。',
  '工作时无需停止 agent。', '当前 Agent 可以不停止。', '不用停掉此 Agent。',
]) {
  test('a later exception cannot override the required stop: ' + contradiction, () => {
    assert.equal(stoppedGuide('请先停止 Agent 后再修改工作目录。' + contradiction), false);
  });
}

for (const extra of ['无需停止其他服务。', '不必停止其它服务。', '无需停止其他 Agent。', '无需重启其他服务。']) {
  test('independent service advice does not negate stopping the current Agent: ' + extra, () => {
    assert.equal(stoppedGuide('请先停止 Agent 后再修改工作目录。' + extra), true);
  });
}

for (const text of [
  '停止后可以修改工作目录。当前 Agent 不停止也行。', '停止后可调整工作目录。Agent 不停止亦可。',
  '请先停止 Agent 后再修改工作目录。无需停止其他服务和当前 Agent。',
  '请先停止 Agent 后再修改工作目录。当前 Agent 不用停。',
  '停止后可调整工作目录。无需停止其他服务，但不停止当前 Agent 也可以。',
]) test('another clause cannot make stopping optional: ' + text, () => assert.equal(stoppedGuide(text), false));

for (const text of [
  '停止后可以修改工作目录。其他服务无需停止。', '停止后可修改工作目录。其他 Agent 不用停止。',
  '请先停止 Agent 后再修改工作目录；无需停止其他服务。',
]) test('non-target notices are independent: ' + text, () => assert.equal(stoppedGuide(text), true));

const changeDirectory = '请先停止 Agent 后再修改工作目录。';
for (const [extra, valid] of [
  ['当前 Agent 不用停即可', false], ['停止 Agent 不是必须的', false],
  ['当前 Agent 可以不停', false], ['当前 Agent 不用停', false],
  ['当前 Agent 不停也行', false], ['停下当前 Agent 是可选的', false],
  ['停止本 Agent 并非必要', false], ['当前 Agent 可以继续运行', false],
  ['其他服务不用停', true], ['其他服务无需停', true], ['不用停其他服务', true],
  ['其他进程不必停下', true], ['无须停掉其它 Agent', true], ['其他服务可以不停', true],
  ['无需停止其他服务', true], ['当前 Agent 运行中', true],
]) {
  for (const text of [extra + '。' + changeDirectory, changeDirectory + extra + '。']) {
    test('the stop requirement applies to this Agent: ' + text, () => {
      assert.equal(stoppedGuide(text), valid);
    });
  }
}

for (const clause of [
  '运行中工作目录只读', '运行中，工作目录只读', 'Agent 运行时目录为只读',
  '运行中工作目录不可编辑', '运行时无法修改工作目录', '运行中不能更改路径',
]) test('read-only while running can follow the stop instruction: ' + clause, () => {
  assert.equal(stoppedGuide(changeDirectory + clause + '。'), true);
});

for (const clause of ['停止后工作目录只读', '运行中工作目录可编辑', '运行时可以更改路径', '停止后不能更改路径']) {
  test('other workspace advice cannot reverse the precondition: ' + clause, () => {
    assert.equal(stoppedGuide(changeDirectory + clause + '。'), false);
  });
}

for (const [message, valid] of [
  ['工作目录可在运行中修改', false], ['工作目录在运行中可修改', false],
  ['可在运行时切换工作目录', false], ['Agent 运行时允许选择新目录', false],
  ['工作目录运行中仍能编辑', false], ['当前 Agent 可以继续运行', false],
  ['其他服务可以继续运行', true], ['其它进程可以保持运行', true],
  ['当前 Agent 运行中，工作目录只读', true], ['当前 Agent 运行中，工作目录不可编辑', true],
  ['运行时不允许修改工作目录', true], ['当前 Agent 运行时不能修改工作目录', true],
  ['运行中可以修改工作目录，其他服务可以继续运行', false],
]) {
  for (const advice of [message + '。' + changeDirectory, changeDirectory + message + '。']) {
    test('the complete running instruction checks the same object in either order: ' + advice,
      () => assert.equal(stoppedGuide(advice), valid));
  }
}

for (const [extra, valid] of [
  ['工作目录可在运行中修改。', false], ['不用停止当前 Agent。', false],
  ['其他服务可以继续运行。', true], ['当前 Agent 运行中，工作目录只读。', true],
]) {
  for (const reversed of [true, false]) test('one visible status with separate paragraphs, reverse=' + reversed + extra, () => {
    const parts = reversed ? [changeDirectory, extra] : [extra, changeDirectory];
    const guide = readInstructions(parts.map(part => '<p>' + part + '</p>').join('') +
      '<p hidden>当前 Agent 可以不停。</p>');
    assert.ok(guide.includes(extra) && guide.includes(changeDirectory));
    assert.ok(!guide.includes('可以不停'));
    assert.equal(stoppedGuide(guide), valid);
  });
}

function readInstructions(markup, field = false) {
  const region = document.createElement('section');
  const status = document.createElement('div');
  status.setAttribute('role', 'status');
  region.append(status);
  if (field) region.innerHTML = markup;
  else status.innerHTML = markup;
  for (const node of [region, ...region.querySelectorAll('*')]) {
    node.checkVisibility = ({ checkVisibilityCSS, checkOpacity } = {}) => {
      if (node.closest('[hidden],input[type=hidden]') || node.style.display === 'contents') return false;
      if (checkVisibilityCSS && getComputedStyle(node).visibility !== 'visible') return false;
      for (let box = node; box; box = box.parentElement) {
        if (box.style.display === 'none' || checkOpacity && box.style.opacity === '0') return false;
      }
      return true;
    };
    const left = Number(node.dataset.left ?? 0);
    const top = Number(node.dataset.top ?? 0);
    const width = node.matches('br') ? 0 : node.style.width ? parseFloat(node.style.width) : 160;
    const height = node.style.height ? parseFloat(node.style.height) : 24;
    node.getBoundingClientRect = () => ({ left, top, width, height, right: left + width, bottom: top + height });
    const inline = getComputedStyle(node).display === 'inline';
    Object.defineProperties(node, {
      clientWidth: { value: inline ? 0 : width }, clientHeight: { value: inline ? 0 : height },
    });
  }
  return workspaceGuidance(region);
}

for (const [part, allowed] of [
  ['其他服务可以继续运行', true],
  ['当前 Agent 运行中，工作目录只读', true],
  ['工作目录可在运行中修改', false],
  ['当前 Agent 不用停', false],
]) {
  for (const flip of [false, true]) {
    const first = '请先停止 Agent 后再修改工作目录';
    const [a, b] = flip ? [part, first] : [first, part];
    for (const [name, markup] of [
      ['line break', a + '<br>' + b],
      ['two spans', '<span>' + a + '</span><span>' + b + '</span>'],
      ['contents', a + '<span style="display:contents"><br><b>' + b + '</b></span>'],
    ]) test('running instructions separated by ' + name + ': ' + a + ' / ' + b, () => {
      const text = readInstructions(markup);
      assert.ok(text.includes(a) && text.includes(b));
      assert.equal(stoppedGuide(text), allowed);
    });
  }
}

for (const markup of [
  '请先停<br hidden>止 Agent 后再修改工作目录',
  '<span>请先</span><span>停止 Agent 后</span>再<strong>修改</strong>工作目录',
  '请先停止 Agent 后再修改<span>工作目录</span><span hidden>当前 Agent 可以不停</span>',
  '请先停止 Agent 后再修改工作目录<br><span hidden>当前 Agent 可以不停</span>',
]) test('inline formatting preserves a single visible instruction: ' + markup, () => {
  const text = readInstructions(markup);
  assert.ok(!text.includes('可以不停'));
  assert.equal(stoppedGuide(text), true);
});

for (const visibility of ['hidden', 'collapse']) {
  for (const reversed of [false, true]) {
    test('text has no visible instructions inside ' + visibility + ' contents, reverse=' + reversed, () => {
      const style = 'display:contents;visibility:' + visibility;
      const hidden = '<span style="' + style + '">当前 Agent 可以不停。</span>';
      const text = readInstructions(reversed ? changeDirectory + hidden : hidden + changeDirectory);
      assert.ok(!text.includes('可以不停'));
      assert.equal(stoppedGuide(text), true);
      assert.equal(stoppedGuide(readInstructions('<span style="' + style + '">' + changeDirectory + '</span>')), false);
      const visible = '<span style="' + style + '"><span style="visibility:visible">当前 Agent 可以不停。</span></span>';
      assert.equal(stoppedGuide(readInstructions(changeDirectory + visible)), false);
    });
  }
}

for (const instruction of [changeDirectory, '若要更改工作目录，请先停止 Agent。']) {
  for (const [extra, valid] of [
    ['其他服务可以继续运行。', true], ['当前 Agent 运行中，工作目录只读。', true],
    ['工作目录可在运行中修改。', false], ['当前 Agent 可以不停。', false],
  ]) for (const reversed of [true, false]) {
    test('the whole directory field includes plain siblings: ' + instruction + extra + reversed, () => {
      const nodes = ['<div role="status">' + instruction + '</div>', '<p>' + extra + '</p>'];
      const detail = (reversed ? nodes.reverse() : nodes).join('');
      const actual = readInstructions('<dl><div><dt>工作目录</dt><dd>/path/不用停</dd></div>' + detail +
        '<p hidden>运行中可修改目录。</p><div><dt>凭据</dt><dd>其他凭据不用停</dd></div></dl>', true);
      assert.ok(actual.includes(extra) && !actual.includes('/path/') && !actual.includes('其他凭据'));
      assert.equal(stoppedGuide(actual), valid);
    });
  }
}
for (const suffix of ['其他服务可以继续运行。', '其他服务不用停。', '当前 Agent 运行中，工作目录只读。']) {
  const main = '若要更改工作目录，请先停止 Agent。';
  for (const text of [main + suffix, suffix + main]) {
    test('a conditional instruction accepts the separate sentence ' + text, () => assert.ok(stoppedGuide(text)));
  }
}

for (const [extra, valid] of [
  ['其他服务无需先停止。', true], ['无需先停止其他服务。', true], ['当前 Agent 继续运行即可。', false],
  ['工作目录可在运行中修改。', false], ['其他服务可以继续运行。', true],
]) for (const reversed of [true, false]) {
  test('directory descriptions after the value, reverse=' + reversed + extra, () => {
    const instruction = '若要更改工作目录，请先停止 Agent。';
    const parts = ['<div role="status">' + instruction + '</div>', '<dd><p>' + extra + '</p></dd>'];
    const detail = (reversed ? parts.reverse() : parts).join('');
    const guide = readInstructions('<dl><div><dt>工作目录</dt><dd>/work</dd></div>' + detail +
      '<div><dt>凭据</dt><dd>不用停</dd></div></dl>', true);
    assert.equal(stoppedGuide(reversed ? extra + instruction : instruction + extra), valid);
    assert.ok(guide.includes(extra) && !guide.includes('/work'));
    assert.equal(stoppedGuide(guide), valid);
  });
}

for (const who of ['其他服务', '其它进程', '其他 Agent', '当前 Agent']) {
  for (const verb of ['继续', '保持', '照常']) {
    const advice = who + verb + '运行即可。';
    const instruction = '若要更改工作目录，请先停止 Agent。';
    for (const text of [advice + instruction, instruction + advice]) {
      test('the running exception depends on its subject: ' + text,
        () => assert.equal(stoppedGuide(text), who !== '当前 Agent'));
    }
  }
}

for (const [sibling, expected] of [
  ['其他说明', true], ['当前 Agent 运行中，工作目录只读', true], ['工作目录可在运行中修改', false], ['当前 Agent 不用停', false],
]) test('unlabelled guidance keeps related siblings and excludes unrelated copy: ' + sibling, () => {
  const guide = readInstructions('<div role="status"><span>请先停止 Agent 后再修改工作目录</span>' +
    '<span>其他服务可以继续运行</span></div><p>' + sibling + '</p><p>凭据概览</p>', true);
  assert.ok(!guide.includes('凭据概览'));
  assert.equal(stoppedGuide(guide), expected);
});

const changeIfStopped = '若要更改工作目录，请先停止 Agent。';
for (const [extra, expected] of [
  ['当前 Agent 必须继续运行。', false], ['当前 Agent 需要保持运行。', false],
  ['请保持当前 Agent 运行。', false], ['本 Agent 应当照常运行。', false],
  ['当前 Agent 必须保持运行状态。', false], ['请让当前 Agent 继续运行。', false],
  ['运行中的 Agent 不允许停止。', false], ['必须继续运行。', false],
  ['当前 Agent 运行中。', true], ['当前 Agent 正在运行。', true], ['当前 Agent 仍在运行。', true],
  ['其他服务必须继续运行。', true], ['其他服务可以继续运行。', true], ['其他进程应保持运行。', true],
]) {
  for (const text of [extra + changeIfStopped, changeIfStopped + extra]) {
    test('the current Agent cannot be required to stay running: ' + text, () => {
      assert.equal(stoppedGuide(text), expected);
    });
  }
}

for (const wrapped of [true, false]) {
  const row = '<dt>工作目录</dt><dd class="agent-edit__mono">/work/当前Agent不用停</dd>';
  const field = wrapped ? '<div>' + row + '</div>' : row;
  const guide = '<p role="status">' + changeIfStopped + '</p>';
  const conflict = '<p>当前 Agent 必须继续运行。</p>';
  const next = '<div><dt>凭据</dt><dd>下一字段</dd></div>';
  for (const [name, markup, valid] of [
    ['following instruction', '<dl>' + field + '</dl>' + guide, true],
    ['following contradiction', '<dl>' + field + guide + '</dl>' + conflict, false],
    ['following first clause', '<dl>' + field + '</dl>' + conflict + guide, false],
    ['following hidden clause', '<dl>' + field + guide + '</dl><div hidden>' + conflict + '</div>', true],
    ['next field in the list', '<dl>' + field + guide + next + '</dl>' + conflict, true],
    ['next list', '<dl>' + field + guide + '</dl><dl>' + next + '</dl>' + conflict, true],
    ['next labelled input', '<dl>' + field + guide + '</dl><label>新字段<input></label>' + conflict, true],
    ['next section', '<dl>' + field + guide + '</dl><h3>新字段</h3>' + conflict, true],
  ]) test('directory field ends before another field: ' + name + ' wrapped=' + wrapped, () => {
    const text = readInstructions(markup, true);
    assert.ok(!text.includes('/work/') && !text.includes('下一字段'));
    assert.equal(stoppedGuide(text), valid);
  });
}

for (const running of ['当前 Agent 正在运行', '当前 Agent 正在运行中', '当前 Agent 处于运行中', 'Agent 目前在运行', 'Agent 已经在运行']) {
  for (const reversed of [true, false]) test('adjacent status and stop instruction: ' + running + reversed, () => {
    const pieces = [running, '若要更改工作目录，请先停止 Agent'];
    if (reversed) pieces.reverse();
    assert.ok(stoppedGuide(readInstructions(pieces.map(part => '<span>' + part + '</span>').join(''))));
  });
}

for (const boundary of ['<label>凭据<input></label>', '<h3>凭据</h3>', '<div><dt>凭据</dt><dd>其他说明</dd></div>']) {
  for (const conflictFirst of [true, false]) test('stop collecting inside a shared container: ' + boundary + conflictFirst, () => {
    const conflict = '<p>当前 Agent 必须继续运行。</p>';
    const mixed = conflictFirst ? conflict + boundary : boundary + conflict;
    const html = '<dl><dt>工作目录</dt><dd>/work</dd></dl><p role="status">' + changeIfStopped + '</p>' +
      '<div><div>' + mixed + '</div><p>下一字段不用停止。</p></div>';
    const detail = readInstructions(html, true);
    assert.equal(detail.includes('必须继续运行'), conflictFirst);
    assert.ok(!detail.includes('凭据') && !detail.includes('下一字段'));
    assert.equal(stoppedGuide(detail), !conflictFirst);
  });
}

const directoryList = '<dl class="agent-edit__facts"><div><dt>工作目录</dt><dd class="agent-edit__mono">/work</dd></div></dl>';
const stopParagraph = '<p role="status">' + changeIfStopped + '</p>';
for (const [description, expected] of [
  ['当前 Agent 必须处于运行状态', false], ['当前 Agent 需要处于运行状态', false],
  ['当前 Agent 必须继续运行', false], ['必须仍在运行中', false], ['本 Agent 必须正在运行', false],
  ['当前 Agent 处于运行状态', true], ['当前 Agent 仍在运行中', true],
  ['其他服务正在运行', true], ['其他进程仍在运行中', true], ['其他服务可以继续运行', true],
]) {
  for (const reversed of [false, true]) test('inline emphasis preserves the full clause ' + description + reversed, () => {
    const sentence = description + '。';
    const ordered = (extra, instruction) => reversed ? instruction + extra : extra + instruction;
    assert.equal(stoppedGuide(ordered(sentence, changeIfStopped)), expected);
    for (const tag of ['strong', 'em', 'span']) {
      for (let cut = 0; cut < description.length; cut++) {
        const emphasis = description.slice(0, cut) + '<' + tag + '>' + description.slice(cut) + '</' + tag + '>。';
        const guide = readInstructions(directoryList + ordered('<p>' + emphasis + '</p>', stopParagraph), true);
        assert.equal(stoppedGuide(guide), expected, tag + ' at ' + cut + ' in ' + description);
      }
    }
  });
}

for (const wrapper of [false, true]) {
  const conflict = '当前 Agent 必须<strong>处于运行状态</strong>。';
  for (const [name, content, ok] of [
    ['only instruction in text', changeIfStopped, true],
    ['direct conflict before status', '当前 Agent 必须继续运行。' + stopParagraph, false],
    ['direct conflict after status', stopParagraph + '当前 Agent 必须继续运行。', false],
    ['mixed emphasis', stopParagraph + conflict, false],
    ['text before next field', stopParagraph + conflict + '<label>凭据<input></label>', false],
    ['text after next field', stopParagraph + '<label>凭据<input></label>' + conflict, true],
    ['next term in a list', stopParagraph + '<dl><dt>凭据</dt><dd>下一项</dd></dl>' + conflict, true],
  ]) test('directory text up to the next field: ' + name + ' wrapped=' + wrapper, () => {
    const html = directoryList + (wrapper ? '<div>' + content + '</div>' : content);
    const guidance = readInstructions(html, true);
    assert.ok(!guidance.includes('下一项') && !guidance.includes('/work'));
    assert.equal(stoppedGuide(guidance), ok);
  });
}

for (const main of ['若要更改工作目录，请先停止 Agent', 'Agent 运行中，工作目录只读。请先停止 Agent 后再修改']) {
  for (const [extra, valid] of [
    ['当前 Agent 必须处于运行状态', false], ['当前 Agent 必须继续运行', false],
    ['其他服务可以继续运行', true], ['其他服务正在运行', true], ['当前 Agent 仍在运行中', true],
  ]) for (const separator of ['。', '，', '；', ',', ';']) {
    for (const clauses of [[main, extra], [extra, main]]) {
      const text = clauses.join(separator) + '。';
      test('a complete side clause is independent of punctuation: ' + text, () => {
        assert.equal(stoppedGuide(text), valid);
      });
    }
  }
}

for (const [sentence, expected] of [
  ['当前 Agent 必须仍在运行中', false], ['当前 Agent 必须处于运行状态', false],
  ['请保持当前 Agent 运行', false], ['当前 Agent 必须继续运行', false], ['当前 Agent 可以不停', false],
  ['其他服务正在运行', true], ['当前 Agent 仍在运行中', true], ['其他服务无需先停止', true],
]) for (const reversed of [true, false]) {
  test('line wrapping preserves the whole instruction: ' + sentence + reversed, () => {
    for (let index = 1; index < sentence.length; index++) {
      const split = sentence.slice(0, index) + '<br>' + sentence.slice(index);
      for (const separator of ['。', '<br>', '']) {
        const main = '若要更改工作目录，请先停止 Agent';
        const parts = reversed ? [split, main] : [main, split];
        const html = directoryList + '<div role="status">' + parts.join(separator) + '</div>';
        assert.equal(stoppedGuide(readInstructions(html, true)), expected, parts.join(separator));
      }
    }
  });
}

for (const [target, permitted] of [
  ['其他进程', false], ['其他服务', false], ['其他 Agent', false], ['别的 Agent', false],
  ['其他进程运行', false], ['其他服务运行', false], ['其他 Agent 运行', false],
  ['当前 Agent', true], ['当前 Agent 运行', true], ['本 Agent', true], ['Agent', true],
]) for (const instruction of [
  `请先停止${target}，再修改工作目录。`, `请先停止${target}后再修改工作目录。`,
  `若要更改工作目录，请先停止${target}。`,
]) test('the stop action applies to the current Agent: ' + instruction, () => {
  assert.equal(stoppedGuide(instruction), permitted);
  const marked = instruction.replace('先停止', '先停止<br>');
  assert.equal(stoppedGuide(readInstructions(marked)), permitted);
});

for (const side of ['其他服务无需停止', '无需停止其他服务', '其他服务无需先停止', '其他服务可以继续运行', '当前 Agent 仍在运行中']) {
  for (const main of ['请先停止 Agent 后再修改工作目录', '若要更改工作目录，请先停止 Agent']) {
    for (const pair of [[main, side], [side, main]]) {
      test('adjacent full statements: ' + pair.join(' / '), () => {
        for (const separator of ['', '<br>', '。<br>']) {
          assert.equal(stoppedGuide(readInstructions(pair.join(separator))), true);
        }
      });
    }
  }
}

for (const state of ['其他服务运行中', '其他进程运行中', '运行中', '运行期间', '运行时，工作目录只读']) {
  const instruction = '若要更改工作目录，请先停止 Agent';
  for (const pair of [[instruction, state], [state, instruction]]) {
    test('complete status next to a conditional stop: ' + pair.join(' / '), () => {
      for (const separator of ['', '<br>', '。', '，']) {
        assert.equal(stoppedGuide(readInstructions(pair.join(separator))), true);
      }
    });
  }
}

for (const [instruction, allowed] of [
  ['请先停止编辑工作目录。', false], ['先停止修改工作目录。', false], ['请先停止更改当前目录。', false],
  ['先停止切换工作目录。', false], ['请先停止调整路径。', false], ['请先停止选择新目录。', false],
  ['请先停止直接编辑工作目录。', false], ['请先停止，编辑工作目录。', false], ['请先停止可修改工作目录。', false],
  ['停止后可修改工作目录。', true], ['请先停止 Agent，再修改工作目录。', true], ['请先停止，再编辑工作目录。', true],
  ['请先停止然后更改工作目录。', true], ['先停止后修改工作目录。', true], ['请先停止才能修改工作目录。', true],
  ['先停止当前 Agent 之后才能调整工作目录。', true], ['请先停止其他进程运行，再修改工作目录。', false],
]) test('a directory status requires two ordered actions: ' + instruction, () => {
  for (const split of ['', '<br>', '<br><br>', '\n']) {
    const status = '<div role="status">' + instruction.replace('停止', '停止' + split) + '</div>';
    assert.equal(stoppedGuide(readInstructions(directoryList + status, true)), allowed, status);
  }
});

for (const extra of ['其他服务正在运行', '当前 Agent 仍在运行中', '其他进程运行中', '当前 Agent 处于运行状态']) {
  const main = '若要更改工作目录，请先停止';
  for (const pair of [[main, extra], [extra, main]]) test('implicit target across a line break: ' + pair.join(' / '), () => {
    const html = directoryList + '<div role="status">' + pair.join('<br>') + '</div>';
    assert.equal(stoppedGuide(readInstructions(html, true)), true);
  });
}

for (const actor of ['', ' Agent', '当前 Agent']) {
  for (const connector of ['方能', '方可', '请再', '然后请再', '才能', '才允许', '可以再', '就可以', '即可']) {
    const text = '先停止' + actor + '，' + connector + '编辑工作目录。';
    test('preserves explicit order with ' + text, () => assert.ok(stoppedGuide(text)));
  }
}

for (const verb of ['编辑', '修改']) {
  test('an explicit target permits a separate directive to ' + verb, () => {
    assert.ok(stoppedGuide('请先停止当前 Agent，' + verb + '工作目录。'));
    assert.equal(stoppedGuide('请先停止，' + verb + '工作目录。'), false);
    assert.equal(stoppedGuide('请先停止其他进程，' + verb + '工作目录。'), false);
  });
}

for (const marker of [
  '', '<input type="hidden">', '<input hidden>', '<input style="display:none">',
  '<div hidden><input></div>', '<label hidden>凭据<input></label>',
  '<div style="display:none"><select></select></div>', '<div style="opacity:0"><textarea></textarea></div>',
  '<input style="visibility:hidden">', '<input style="width:0">', '<label><input type="hidden"></label>',
  '<div class="ui-field"><input hidden></div>', '<dl hidden><dt>凭据</dt><dd>其他值</dd></dl>',
]) for (const reversed of [true, false]) {
  test('an unrendered field cannot cut off visible guidance: ' + marker + reversed, () => {
    const conflict = '当前 Agent 必须继续运行。';
    const parts = [stopParagraph, '<p>' + conflict + '</p>'];
    if (reversed) parts.reverse();
    const html = directoryList + parts.join(marker) + '<label>下一字段<input></label>边界之外';
    const value = readInstructions(html, true);
    assert.ok(value.includes(changeIfStopped) && value.includes(conflict));
    assert.ok(!value.includes('边界之外') && !value.includes('下一字段'));
    assert.equal(stoppedGuide(value), false);
  });
}

for (const marker of ['<input>', '<label>凭据</label>', '<label><input></label>', '<label style="display:contents">凭据</label>']) {
  test('a rendered next field ends the instruction: ' + marker, () => {
    const html = directoryList + stopParagraph + marker + '当前 Agent 必须继续运行。';
    const value = readInstructions(html, true);
    assert.ok(value.includes(changeIfStopped) && !value.includes('必须继续运行'));
    assert.equal(stoppedGuide(value), true);
  });
}

for (const [target, expected] of [
  ['运行当前 Agent', true], ['当前 Agent 运行', true], ['运行 Agent', true], ['Agent 运行', true],
  ['运行其他进程', false], ['其他进程运行', false], ['运行其他 Agent', false], ['运行', false], ['', false],
]) test('the comma form requires an explicit target in either word order: ' + target, () => {
  const status = '<div role="status">请先停止' + target + '，修改工作目录。</div>';
  assert.equal(stoppedGuide(readInstructions(directoryList + status, true)), expected);
});

for (const label of [
  '<div>工作目录</div>', '<p>工作目录</p>', '<span>工作</span><strong>目录</strong>',
  '<div>工作</div><div>目录</div>', '<p><span hidden>其他</span>工作目录</p>',
]) test('formatting inside the directory label does not turn it into guidance: ' + label, () => {
  const markup = '<dl><dt>' + label + '</dt><dd>/work</dd></dl>' + stopParagraph;
  const instruction = readInstructions(markup, true);
  assert.ok(!instruction.includes('/work'));
  assert.equal(stoppedGuide(instruction), true);
  const conflict = readInstructions(markup + '<input hidden>当前 Agent 必须继续运行。', true);
  assert.equal(stoppedGuide(conflict), false);
});

for (const [layout, field] of [
  ['direct', '<input type="checkbox">'],
  ['wrapped', '<div class="ui-field"><input type="checkbox"></div>'],
  ['label', '<label>另一选项<input type="checkbox"></label>'],
]) {
  for (const [state, style, visible] of [
    ['empty', 'height:0;overflow:hidden', false],
    ['collapsed', 'height:0;overflow:hidden', false],
    ['expanded', 'height:40px;overflow:hidden', true],
    ['clipped', 'height:0;overflow:clip', false],
    ['collapsed horizontally', 'width:0;overflow-x:hidden', false],
    ['overflow visible', 'height:0;overflow:visible', true],
    ['partly visible', 'height:10px;overflow:hidden', true],
  ]) test('directory field boundary for ' + layout + ' / ' + state, () => {
    const middle = '<div style="' + style + '">' + (state === 'empty' ? '' : field) + '</div>';
    const conflict = '当前 Agent 必须继续运行。';
    const html = directoryList + stopParagraph + middle + '<p>' + conflict + '</p>';
    const value = readInstructions(html, true);
    assert.ok(value.includes(changeIfStopped));
    assert.equal(value.includes(conflict), !visible);
    assert.equal(stoppedGuide(value), visible);
  });
}

for (const [side, field] of [
  ['top', '<input data-top="40" type="checkbox">'],
  ['left', '<div class="ui-field"><input type="checkbox" data-left="40"></div>'],
  ['nested', '<div data-top="30" style="height:20px;overflow:hidden"><input data-top="30" type="checkbox"></div>'],
  ['text', '<h3 data-top="40">下一字段</h3>'],
]) test('disjoint clipping rectangles cannot end the instruction: ' + side, () => {
  const middle = '<div style="width:20px;height:20px;overflow:hidden">' + field + '</div>';
  const value = readInstructions(directoryList + stopParagraph + middle + '当前 Agent 必须继续运行。', true);
  assert.ok(value.includes('必须继续运行'));
  assert.equal(stoppedGuide(value), false);
});

for (const tag of ['span', 'label']) {
  test('overflow on a non-replaced inline ' + tag + ' cannot hide a visible boundary or instruction', () => {
    const extra = '<' + tag + ' style="display:inline;overflow:hidden">当前 Agent 必须继续运行。</' + tag + '>';
    const field = '<' + tag + ' style="display:inline;overflow:hidden"><input type="checkbox"></' + tag + '>';
    if (tag === 'span') assert.equal(stoppedGuide(readInstructions(directoryList + stopParagraph + extra, true)), false);
    const next = readInstructions(directoryList + stopParagraph + field + '当前 Agent 必须继续运行。', true);
    assert.equal(stoppedGuide(next), true);
  });
}

for (const [first, second, valid] of [
  ['当前 Agent 运行中，工作目录只读。', '请先停止 Agent 后再修改。', false],
  [changeDirectory, '当前 Agent 必须继续运行。', true],
]) test('clipping a second line leaves only the visible characters of ' + first, () => {
  const range = document.createRange();
  const box = top => ({ left: 0, right: 120, top, bottom: top + 16, width: 120, height: 16 });
  range.getClientRects = () => {
    if (!range.startContainer.textContent.includes('\n')) return [box(0)];
    if (range.startOffset > first.length) return [box(24)];
    return range.endOffset <= first.length ? [box(0)] : [box(0), box(24)];
  };
  const mock = vi.spyOn(document, 'createRange').mockReturnValue(range);
  try {
    const markup = '<p style="white-space:pre-line;height:24px;overflow:hidden">' + first + '\n' + second + '</p>';
    const guidance = readInstructions(directoryList + markup, true);
    assert.ok(guidance.includes(first) && !guidance.includes(second));
    assert.equal(stoppedGuide(guidance), valid);
  } finally {
    mock.mockRestore();
  }
});

for (const [kind, field, boundary] of [
  ['absolute', '<div style="clip-path:inset(50%)"><input type="checkbox" style="position:absolute"></div>', false],
  ['wrapped', '<div style="clip-path:inset(50%)"><label><input style="position:absolute"></label></div>', false],
  ['partial', '<input style="clip-path:inset(0 60% 0 0);pointer-events:none">', true],
  ['disjoint', '<div style="clip-path:inset(0 60% 0 0)"><input style="clip-path:inset(0 0 0 60%)"></div>', false],
  ['empty label', '<label style="clip-path:inset(0 100% 0 0)">凭据</label>', false],
]) test('field boundary depends on the exposed area: ' + kind, () => {
  const value = readInstructions(directoryList + stopParagraph + field + '<p>当前 Agent 必须继续运行。</p>', true);
  assert.equal(value.includes('必须继续运行'), !boundary);
  assert.equal(stoppedGuide(value), boundary);
});
