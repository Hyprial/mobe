/** F18.01. Approve only the private directory of an isolated, stopped Pi Agent. */
import assert from 'node:assert/strict';
import { mkdir, realpath } from 'node:fs/promises';
import { join } from 'node:path';
import { launchBrowser, openContacts } from '../support/browser.mjs';
import { CONNECTED_READY, waitFor } from '../support/home.mjs';
import { withWorkerModel } from './chat-worker.mjs';
import { tab, writeMethods } from './agent-setup.mjs';
import { button, inBrowser } from './journey.mjs';
import { discardWorkspace, readWorkspace } from './workspace-evidence.mjs';

const name = 'workspace-pi';
const configuration = { harness: 'pi', model: 'mobe-e2e-local/e2e-model' };
const start = 'agent.start';
const forbidden = [...writeMethods.filter(key => key !== start),
  'agent.create', 'agent.cell.update', 'agent.model.configure', 'agent.reset', 'agent.delete'];

export function approvedStart(agent, cwd, params, body) {
  const expected = params?.expectedAgent;
  const result = body?.result;
  return Boolean(agent.agentId && agent.createdAtMs && agent.uri && agent.actor &&
    params?.name === agent.agentId && params.harness === 'pi' && params.approve === true &&
    expected?.actor === agent.actor && expected.uri === agent.uri && expected.createdAtMs === agent.createdAtMs &&
    params.expectedStopped === true && params.expectedCwd === agent.cwd && params.cwd === cwd && cwd !== agent.cwd &&
    !('sessionRef' in params) && body?.schemaVersion === 1 && body.dispatch === 'dispatched' &&
    body.method === start && body.ok === true && typeof body.requestId === 'string' && body.requestId.trim() &&
    result?.ok === true && result.accepted === true && result.running === true &&
    typeof result.sessionRef === 'string' && result.sessionRef.trim());
}

export function savedWorkspace(agent, cwd, rows, running) {
  const matches = rows.filter(row =>
    row.actor === agent.actor || row.uri === agent.uri || row.agentId === agent.agentId);
  const [row] = matches;
  if (matches.length !== 1 || row.agentId !== agent.agentId || row.actor !== agent.actor ||
    row.uri !== agent.uri || row.createdAtMs !== agent.createdAtMs || row.cwd !== cwd) return false;
  return running
    ? row.status === 'online' && row.harness === 'pi' && !!row.lastSessionId
    : row.status === 'offline' && row.harness === null;
}

const stopInstruction = /先\s*停止|停止\s*(?:运行\s*)?(?:Agent\s*)?[之以]?后/u;

const anotherService = '(?:其他|其它|其余|别的)(?:服务|进程|Agent)';
const optionalStop = '(?:无需|无须|不必|不用|不需要?|(?:可(?:以)?)?不)';
const stopVerb = '(?:先)?停(?:止|掉|下)?';
const unrelatedStop = new RegExp(
  '^(?:' + optionalStop + stopVerb + anotherService + '|' + anotherService + optionalStop + stopVerb + ')$', 'iu',
);

const otherRunning = new RegExp(
  '^' + anotherService + '(?:也|仍)?(?:可(?:以)?|允许|能|必须|需要?|应当?|须)?(?:继续|保持|照常)?运行(?:即可)?$', 'iu',
);
const runningState = new RegExp(
  '^(?:(?:当前|本)?Agent|' + anotherService + ')?(?:当前|目前)?' +
  '(?:运行(?:中|时|期间)|(?:还|仍|正|已|已经)?在运行中?|(?:正|仍|还)?处于运行(?:中|状态))$', 'iu',
);

function conflictingAdvice(part) {
  if (unrelatedStop.test(part) || otherRunning.test(part) || runningState.test(part)) return false;
  return /停|运行/u.test(part);
}

const readOnlyState = /^(?:(?:当前|本)?Agent)?(?:运行[中时]|运行期间)?(?:当前)?(?:工作)?(?:目录|路径)(?:为?只读|不可编辑)$/iu;
const deniedChange = /^(?:(?:当前|本)?Agent)?(?:运行[中时]|运行期间)(?:不能|无法|不可以?|不允许|未允许|无权|禁止|不支持)(?:直接|立即|马上)?(?:修改|更改|编辑|调整|切换|选择)(?:当前)?(?:工作)?(?:目录|路径)$/iu;
const requestedChange = /^(?:若要|若需|如需|如果要|如果需要|要|想要)(?:修改|更改|编辑|调整|切换|选择)(?:当前)?(?:工作)?(?:目录|路径)$/u;

function reversesChange(sentence) {
  const state = sentence.replace(/[，,]/gu, '');
  if (readOnlyState.test(state) || deniedChange.test(state)) return false;
  return sentence.split(/[，,]/u).some(part => !readOnlyState.test(part) && !deniedChange.test(part) &&
    (conflictingAdvice(part) || /目录|路径|修改|更改|编辑|调整|切换|选择/u.test(part)));
}

export function workspaceGuidance(region) {
  const shown = node => node.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
  const labels = Array.from(region.querySelectorAll('dt')).filter(label => shown(label) && label.textContent.trim() === '工作目录');
  if (labels.length > 1) return '';
  const [label] = labels;
  const startsField = 'dt,dl,label,fieldset,legend,input,textarea,select,h1,h2,h3,h4,h5,h6,[role="heading"],.ui-field';
  const end = label && Array.from(region.querySelectorAll(startsField))
    .find(node => label.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING);
  const text = node => {
    if (end && (node === end || end.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING)) return '';
    if (node.nodeType === 3) {
      let box = node.parentElement;
      if (getComputedStyle(box).visibility !== 'visible') return '';
      while (box && getComputedStyle(box).display === 'contents') box = box.parentElement;
      return box?.checkVisibility({ checkOpacity: true }) ? node.textContent : '';
    }
    if (node.nodeType !== 1) return '';
    if (node.matches('br')) return shown(node) ? '。' : '';
    if (getComputedStyle(node).display !== 'contents') {
      if (!node.checkVisibility({ checkOpacity: true })) return '';
      const rect = node.getBoundingClientRect();
      if (!rect.width || !rect.height) return '';
    }
    const value = Array.from(node.childNodes, text).join('').trim();
    return value && node.matches('p,li,div') ? '。' + value + '。' : value;
  };
  if (!label) {
    const related = /目录|路径|运行|停|修改|更改|编辑|调整|切换|选择/u;
    return Array.from(region.childNodes, text).join('').split(/(?<=。)/u).filter(part => related.test(part)).join('');
  }
  const description = [];
  const value = label.nextElementSibling;
  for (let start = label; start !== region; start = start.parentElement) {
    for (let node = start.nextSibling; node; node = node.nextSibling) {
      if (node === value && node.matches('dd')) {
        description.push(...node.querySelectorAll(':scope > p,:scope > [role="status"],:scope > [role="note"]'));
      } else description.push(node);
    }
  }
  return description.map(text).join('');
}

function independentState(clause) {
  const state = clause.replace(/[，,]/gu, '');
  return runningState.test(clause) || otherRunning.test(clause) || unrelatedStop.test(clause) ||
    readOnlyState.test(state) || deniedChange.test(state);
}

function separateState(sentence) {
  const stop = stopInstruction.exec(sentence);
  if (!stop || unrelatedStop.test(sentence)) return sentence;
  let first = 0;
  let last = sentence.length;
  for (let i = stop.index; i > 0; i--) {
    if (independentState(sentence.slice(0, i))) {
      first = i;
      break;
    }
  }
  for (let i = stop.index + stop[0].length; i < sentence.length; i++) {
    if (independentState(sentence.slice(i))) {
      last = i;
      break;
    }
  }
  const main = sentence.slice(first, last).replace(/^[，,]+|[，,]+$/gu, '');
  return [sentence.slice(0, first), main, sentence.slice(last)].filter(Boolean).join('。');
}

export function stoppedGuide(text) {
  const value = text?.replace(/\s+/gu, '').replace(/[^。；;！!]+/gu, separateState).replace(/。+/gu, '。');
  if (!value || !/(?:目录|路径)/u.test(value)) return false;
  const target = value.replace(/[^，,。；;！!]+/gu, part => unrelatedStop.test(part) ? ' '.repeat(part.length) : part);
  const stop = stopInstruction.exec(target);
  if (!stop) return false;
  const before = value.slice(0, stop.index);
  const prefix = before.split(/[。；;！!]/u);
  const lead = prefix.pop();
  const parts = lead.split(/[，,]/u);
  const context = parts.pop();
  if (!/^(?:请您?|需(?:要)?|必须|只有|仅在|在|应当?|须|Agent|工作目录只读)?$/u.test(context) &&
    !requestedChange.test(context)) return false;
  if (requestedChange.test(parts.at(-1))) parts.pop();
  if (prefix.some(reversesChange) || reversesChange(parts.join('，'))) return false;
  const next = value.slice(stop.index + stop[0].length);
  const [actionClause, ...rest] = next.split(/[。！!]/u);
  if (rest.some(reversesChange)) return false;
  const step = actionClause.split(/[，,；;]/u).filter(part => !independentState(part)).join('，');
  if (/^(?:运行)?(?:Agent)?$/u.test(step)) {
    const clause = before.replace(/(?:请您?|需要?|必须)?$/u, '').replace(/[，,；;]$/u, '').split(/[，,。；;！!]/u).at(-1);
    return requestedChange.test(clause);
  }
  const instruction = step
    .replace(/^(?:运行)?(?:Agent)?(?:[之以]?后)?[，,；;]?(?:然后)?(?:请)?/u, '')
    .replace(/^(?:才|就|仍|方|即)?(?:能(?:够)?|可(?:以)?|允许)?(?:再)?(?:直接)?/u, '');
  const action = /^(?:修改|更改|编辑|调整|切换|选择)((?:当前|新的?|此|原有)?(?:工作)?(?:目录|路径))?$/u.exec(instruction);
  return !!action && (!!action[1] || /(?:目录|路径)/u.test(before));
}

async function request(ipc, method, params) {
  try {
    return await ipc(method, params);
  } catch (error) {
    let code;
    try {
      code = JSON.parse(error.message)?.code;
    } catch {
      throw error;
    }
    if (typeof code === 'string' && /^[A-Z][A-Z_0-9]*$/u.test(code)) assert.fail('Agent operation rejected: ' + code);
    throw error;
  }
}

async function prepare(ipc, cwd) {
  const { agent, created } = await ipc('agent.create', { name, cwd, preferredHarness: 'pi' }) ?? {};
  assert.ok(created === true && agent?.actor === name && agent.agentId && agent.uri && agent.createdAtMs && agent.cwd === cwd);
  const identity = { name: agent.uri };
  const status = await ipc('agent.model.status', identity);
  assert.ok(Number.isSafeInteger(status?.cell?.revision));
  const configured = await ipc('agent.model.configure', {
    ...identity, operationId: 'workspace-model', configuration,
    expectedCellRevision: status.cell.revision, expectedBindingRevision: status.binding?.bindingRevision ?? 0,
  });
  assert.ok(configured?.ok === true && configured.agentId === agent.agentId);
  const observed = (await ipc('agent.model.status', identity))?.binding?.configuration;
  assert.ok(observed?.harness === configuration.harness && observed.model === configuration.model);
  return agent;
}

async function exercise({ page, ipc, count }, { check, block }, agent, paths) {
  const [original, selected, discarded] = paths;
  const reads = async () => (await ipc('agent.list')).agents;
  const load = async () => (await ipc('agent.cell.get', { name: agent.uri }))?.cell;
  const fixed = await load();
  assert.ok(fixed?.cellId && Number.isSafeInteger(fixed.revision) && fixed.params);
  assert.deepEqual(fixed.members?.filter(member => member.role === 'harness').map(member => member.ref), [agent.uri]);
  const starts = [];
  const endpoint = new URL('/daemon/request/' + start, page.url()).href;
  const record = request => {
    if (request.url() === endpoint && request.method() === 'POST') starts.push(request);
  };
  const local = async (cwd, n, running = false) => {
    assert.ok(savedWorkspace(agent, cwd, await reads(), running));
    const cell = await load();
    assert.ok(cell?.cellId && cell.cellId === fixed.cellId && cell.revision === fixed.revision);
    assert.deepEqual(cell.members, fixed.members);
    assert.deepEqual(cell.params, fixed.params);
    for (const path of paths) assert.ok(!JSON.stringify([cell.params, cell.members]).includes(path));
    for (const key of forbidden) assert.equal(count(key), 0);
    assert.equal(count(start), n);
    assert.equal(starts.length, n);
  };
  const form = page.getByRole('region', { name: '编辑 ' + name, exact: true });
  const run = form.getByRole('region', { name: '本机运行', exact: true });
  const input = run.getByRole('textbox', { name: '工作目录', exact: true });
  const openWorkspace = async (reload = true) => {
    if (reload) await page.reload({ waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    await openContacts(page);
    await page.locator('[data-contacts-group="agents"]').getByText(name, { exact: true }).click();
    const detail = page.getByRole('complementary', { name, exact: true });
    await button(detail, '编辑资料').click();
    await tab(form, '运行').click();
    await run.waitFor();
  };
  const editable = async (cwd, reload) => {
    await openWorkspace(reload);
    await input.waitFor();
    assert.ok(await input.isEditable() && await readWorkspace(form, cwd));
  };
  const approval = page.getByRole('dialog', { name: '允许 Pi 在此目录运行？', exact: true });
  const review = async () => {
    const save = button(form, '保存并启动');
    await save.waitFor();
    assert.ok((await form.innerText()).includes(selected));
    assert.equal(await button(form, '仅保存').count(), 0);
    await save.click();
    await approval.waitFor();
    const words = await approval.innerText();
    assert.ok(words.includes(selected) && words.includes('读取和修改文件') && words.includes('执行命令'));
    await local(original, 0);
  };
  page.on('request', record);
  try {
    const approved = await check('action', async () => {
      await editable(original, false);
      await local(original, 0);
      await input.fill(selected);
      assert.ok(await readWorkspace(form, selected));
      await button(form, '检查并发布').click();
      await review();
      await button(approval, '取消启动').click();
      await approval.waitFor({ state: 'hidden' });
      await local(original, 0);
      await review();
      const [response] = await Promise.all([
        page.waitForResponse(r => r.url() === endpoint && r.request().method() === 'POST', { timeout: 65000 }),
        button(approval, '允许并启动').click(),
      ]);
      assert.equal(response.status(), 200);
      assert.equal(starts.length, 1);
      assert.equal(response.request(), starts[0]);
      const body = await response.json();
      const requestId = body.requestId ?? await response.headerValue('x-mobe-request-id');
      assert.ok(approvedStart(agent, selected, starts[0].postDataJSON(), { ...body, requestId }));
      console.log('F18.01 cancelled without writing, then approved one Pi start');
    });
    if (!approved) {
      block('outcome', 'No verified workspace change');
      block('recovery', 'Start was not confirmed');
      return;
    }
    const running = await check('outcome', async () => {
      await waitFor(async () => savedWorkspace(agent, selected, await reads(), true), 'Pi online in selected folder');
      await local(selected, 1, true);
    });
    if (!running) {
      block('recovery', 'Could not verify the running Agent');
      return;
    }
    await check('outcome', async () => {
      await openWorkspace();
      await run.getByText('工作目录', { exact: true }).waitFor();
      const guidance = async () => stoppedGuide(await run.evaluate(workspaceGuidance));
      await waitFor(guidance, 'instructions for changing a running Agent directory', 8500);
      const readOnly = await input.count() === 0 && await readWorkspace(form, selected);
      const guide = await guidance();
      console.log('F18.01 running workspace', { readOnly, guide });
      await local(selected, 1, true);
      assert.ok(readOnly && guide);
    });
    await check('recovery', async () => {
      assert.ok((await ipc('agent.stop', { name: agent.agentId })).ok);
      await waitFor(async () => savedWorkspace(agent, selected, await reads(), false), 'Pi stopped in selected folder');
      await editable(selected);
      assert.ok(await discardWorkspace(form, selected, discarded));
      await local(selected, 1);
      await editable(selected);
      await local(selected, 1);
      console.log('F18.01 original Agent reopened after stop and discard, no additional start or sharing');
    });
  } finally {
    page.off('request', record);
  }
}

async function startWithModel(steps) {
  await withWorkerModel(name, steps.block, async ({ root, ipc: raw, daemon }) => {
    const ipc = (method, params) => request(raw, method, params);
    const base = await realpath(root);
    const paths = ['old', 'new', 'unused'].map(path => join(base, path));
    for (const path of paths) await mkdir(path, { mode: 0o700 });
    const agent = await prepare(ipc, paths[0]);
    const browser = await launchBrowser();
    try {
      await inBrowser({
        root, browser, socket: daemon.upstreamPath,
        visit: session => exercise({ ...session, ipc }, steps, agent, paths),
      });
    } finally {
      try {
        const rows = (await ipc('agent.list')).agents;
        if (rows.some(row => row.agentId === agent.agentId && row.uri === agent.uri && row.harness)) {
          await ipc('agent.stop', { name: agent.agentId });
        }
      } finally {
        await browser.close();
      }
    }
  });
}

export async function startInWorkspace(steps) {
  let finished;
  try {
    finished = await steps.check('action', () => startWithModel(steps));
  } catch (error) {
    if (!/^IPC [\w.]+ (?:timed out|closed)/u.test(error.message)) throw error;
    steps.block('action', 'Isolated Agent communication interrupted');
  }
  if (!finished) {
    steps.block('outcome', 'Agent start preparation did not complete');
    steps.block('recovery', 'No confirmed run to reopen');
  }
}
