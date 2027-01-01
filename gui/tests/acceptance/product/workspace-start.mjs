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

const currentAgent = '(?:(?:(?:当前|本|此|本机)的?)?Agent)';
const anotherService = '(?:其他|其它|其余|别的)(?:服务|进程|Agent)';
const directory = '(?:(?:当前|新的?|此|原有)?(?:工作)?(?:目录|路径))';
const change = '(?:修改|更改|编辑|调整|切换|选择)';
const precondition = '(?:请您?|需(?:要)?|必须|只有|仅在|在|应当?|须)?';
const runningDescription = `(?:${currentAgent}|${anotherService})?(?:当前|目前)?` +
  '(?:运行(?:中|时|期间)|(?:还|仍|正|已|已经)?在运行中?|(?:正|仍|还)?处于运行(?:中|状态))';
const runningState = new RegExp(`^${runningDescription}`, 'iu');
const namedTarget = `(?:${currentAgent}(?:的?运行(?!中|时|期间))?|运行${currentAgent})`;
const stopTarget = `(?:${namedTarget}|运行(?!中|时|期间))`;
const stopAction = `停止${stopTarget}?`;
const permission = '(?:能(?:够)?|可(?:以)?|允许)';
const ordered = `(?=然后|请?(?:才|就|方|即|仍?${permission}?再))`;
const afterStop = new RegExp(
  `^${precondition}(?:(?:先)?${stopAction}[之以]?后[，,；;]?|` +
  `先停止${namedTarget}[，,；;]|先${stopAction}[，,；;]?${ordered})` +
  `(?:然后)?请?(?:才|就|仍|方|即)?${permission}?再?(?:直接)?${change}${directory}?`, 'iu',
);
const beforeChange = new RegExp(
  `^(?:若要|若需|如需|如果要|如果需要|要|想要)${change}${directory}[，,；;]?${precondition}` +
  `先停止(?:${stopTarget}|(?=[，,。；;！!]|$|${runningDescription}))`, 'iu',
);

const optionalStop = '(?:无需|无须|不必|不用|不需要?|(?:可(?:以)?)?不)(?:先)?(?:停(?:止|掉|下)?|重启)';
const otherServiceAdvice = new RegExp(
  `^(?:${optionalStop}${anotherService}|${anotherService}${optionalStop}|` +
  `${anotherService}(?:也|仍)?(?:可(?:以)?|允许|能|必须|需要?|应当?|须)?(?:继续|保持|照常)?运行(?:即可)?)`, 'iu',
);
const readOnly = new RegExp(`^${directory}(?:为?只读|不可编辑)`, 'u');
const deniedChange = new RegExp(
  `^${currentAgent}?(?:运行[中时]|运行期间)[，,]?(?:不能|无法|不可以?|不允许|未允许|无权|禁止|不支持)` +
  `(?:直接|立即|马上)?${change}${directory}`, 'iu',
);

export function workspaceGuidance(region) {
  const shown = node => node.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
  const clips = /^(?:hidden|clip|auto|scroll)$/u;
  const parentBox = node => {
    const position = getComputedStyle(node).position;
    if (position === 'absolute' || position === 'fixed') return node.offsetParent;
    return node.parentElement;
  };
  const geometry = new Map();
  const number = value => parseFloat(value) || 0;
  const referenceBox = (node, frame = 'border-box') => {
    const bounds = node.getBoundingClientRect();
    const style = getComputedStyle(node);
    let scaleX = node.currentCSSZoom ?? 1, scaleY = scaleX;
    for (let ancestor = node; ancestor; ancestor = ancestor.parentElement) {
      const css = getComputedStyle(ancestor);
      if (css.transform && css.transform !== 'none') {
        const transform = new DOMMatrixReadOnly(css.transform);
        scaleX *= transform.a;
        scaleY *= transform.d;
      }
      if (css.scale && css.scale !== 'none') {
        const [x, y = x] = css.scale.split(/\s+/u).map(Number);
        scaleX *= x;
        scaleY *= y;
      }
    }
    const edge = side => {
      if (frame === 'border-box') return 0;
      const border = number(style['border' + side + 'Width']);
      return frame === 'content-box' ? border + number(style['padding' + side]) : border;
    };
    const left = edge('Left'), top = edge('Top');
    const x = (scaleX < 0 ? bounds.right : bounds.left) + scaleX * left;
    const y = (scaleY < 0 ? bounds.bottom : bounds.top) + scaleY * top;
    const width = Math.max(0, bounds.width / Math.abs(scaleX || 1) - left - edge('Right'));
    const height = Math.max(0, bounds.height / Math.abs(scaleY || 1) - top - edge('Bottom'));
    return { x, y, width, height, scaleX, scaleY };
  };
  const restrict = (area, frame, left, top, right, bottom, horizontal = true, vertical = true) => {
    const { x, y, scaleX, scaleY } = frame;
    if (horizontal) {
      area.left = Math.max(area.left, x + scaleX * (scaleX < 0 ? right : left));
      area.right = Math.min(area.right, x + scaleX * (scaleX < 0 ? left : right));
    }
    if (vertical) {
      area.top = Math.max(area.top, y + scaleY * (scaleY < 0 ? bottom : top));
      area.bottom = Math.min(area.bottom, y + scaleY * (scaleY < 0 ? top : bottom));
    }
  };
  const distance = (value, size) => value.endsWith('%') ? parseFloat(value) * size / 100 : parseFloat(value);
  const outline = (frame, path) => {
    const { width, height } = frame;
    const shape = new Path2D();
    const polygon = /^polygon\((?:(evenodd|nonzero),\s*)?([^()]+)\)$/u.exec(path);
    const curved = /^(circle|ellipse)\(([^()]*)\)$/u.exec(path);
    const rounded = /^inset\(([^()]+) round ([^()]+)\)$/u.exec(path);
    if (polygon) {
      for (const point of polygon[2].split(',')) {
        const [x, y] = point.trim().split(/\s+/u);
        shape.lineTo(distance(x, width), distance(y, height));
      }
      shape.closePath();
    } else if (curved) {
      const [radii, position = '50% 50%'] = curved[2].split(/\bat\b/u);
      const [cx, cy = '50%'] = position.trim().split(/\s+/u);
      const x = distance(cx, width);
      const y = distance(cy, height);
      const radius = (value, size, edges) => {
        if (!value || value === 'closest-side') return Math.min(...edges.map(Math.abs));
        if (value === 'farthest-side') return Math.max(...edges.map(Math.abs));
        return distance(value, size);
      };
      const [rx, ry] = radii.trim().split(/\s+/u);
      if (curved[1] === 'circle') {
        const r = radius(rx, Math.hypot(width, height) / Math.SQRT2, [x, width - x, y, height - y]);
        shape.arc(x, y, r, 0, Math.PI * 2);
      } else {
        shape.ellipse(x, y, radius(rx, width, [x, width - x]), radius(ry, height, [y, height - y]), 0, 0, Math.PI * 2);
      }
    } else if (rounded) {
      const [t, r = t, b = t, l = r] = rounded[1].split(/\s+/u);
      const left = distance(l, width);
      const top = distance(t, height);
      const w = width - left - distance(r, width);
      const h = height - top - distance(b, height);
      const [horizontal, vertical = horizontal] = rounded[2].split(/\s*\/\s*/u);
      const expand = (spec, size) => {
        const [a, b = a, c = a, d = b] = spec.split(/\s+/u);
        return [a, b, c, d].map(value => distance(value, size));
      };
      const ys = expand(vertical, h);
      if (w > 0 && h > 0) shape.roundRect(left, top, w, h, expand(horizontal, w).map((x, i) => ({ x, y: ys[i] })));
    } else return null;
    const drawn = new Path2D();
    const matrix = new DOMMatrix().translate(frame.x, frame.y).scale(frame.scaleX, frame.scaleY);
    drawn.addPath(shape, matrix);
    return { outline: drawn, rule: polygon?.[1] ?? 'nonzero' };
  };
  const crop = (area, node, path) => {
    if (!geometry.has(node)) {
      const ref = /\s+(border-box|padding-box|content-box)$/u.exec(path);
      const frame = referenceBox(node, ref?.[1]);
      const clip = ref ? path.slice(0, ref.index) : path;
      const inset = /^inset\((?!.*round)([^()]+)\)$/u.exec(clip);
      if (inset) {
        const [top, right = top, bottom = top, left = right] = inset[1].trim().split(/\s+/u);
        const { width, height } = frame;
        const edges = [distance(left, width), distance(top, height), width - distance(right, width), height - distance(bottom, height)];
        geometry.set(node, { frame, edges });
      } else geometry.set(node, { mask: outline(frame, clip) });
    }
    const { mask, frame, edges } = geometry.get(node);
    if (edges) restrict(area, frame, ...edges);
    else if (mask) area.masks.push(mask);
    else area.unknown = true;
  };
  const limits = (node, container) => {
    const area = { left: -Infinity, top: -Infinity, right: Infinity, bottom: Infinity, masks: [] };
    for (let box = node; box; box = box.parentElement) {
      const style = getComputedStyle(box);
      if (style.clipPath && style.clipPath !== 'none') crop(area, box, style.clipPath);
      if (box !== container) continue;
      container = parentBox(box);
      if (style.display === 'contents' || style.display === 'inline') continue;
      const both = clips.test(style.overflow) || /\b(?:paint|strict|content)\b/u.test(style.contain);
      const clipX = both || clips.test(style.overflowX);
      const clipY = both || clips.test(style.overflowY);
      if (!clipX && !clipY) continue;
      const margin = style.overflowClipMargin || '0px';
      const boxType = margin.match(/(?:content|padding|border)-box/u)?.[0] || 'padding-box';
      const amount = number(margin.split(' ').at(-1));
      const extendX = style.overflowX === 'clip';
      const extendY = style.overflowY === 'clip';
      if (clipX) {
        const frame = referenceBox(box, extendX ? boxType : 'padding-box');
        const extra = extendX ? amount : 0;
        restrict(area, frame, -extra, 0, frame.width + extra, 0, true, false);
      }
      if (clipY) {
        const frame = referenceBox(box, extendY ? boxType : 'padding-box');
        const extra = extendY ? amount : 0;
        restrict(area, frame, 0, -extra, 0, frame.height + extra, false, true);
      }
    }
    return area;
  };
  let canvas;
  const exposed = (rect, area) => {
    const left = Math.max(area.left, rect.left);
    const right = Math.min(area.right, rect.right);
    const top = Math.max(area.top, rect.top);
    const bottom = Math.min(area.bottom, rect.bottom);
    const rounding = Math.max(1, Math.abs(left), Math.abs(right), Math.abs(top), Math.abs(bottom)) * 2 ** -22;
    if (!(right - left > rounding && bottom - top > rounding)) return false;
    if (!area.masks.length) return true;
    const size = 32;
    canvas ??= new OffscreenCanvas(size, size).getContext('2d', { willReadFrequently: true });
    canvas.clearRect(0, 0, size, size);
    canvas.save();
    canvas.scale(size / (right - left), size / (bottom - top));
    canvas.translate(-left, -top);
    for (const mask of area.masks) canvas.clip(mask.outline, mask.rule);
    canvas.fillRect(left, top, right - left, bottom - top);
    canvas.restore();
    return canvas.getImageData(0, 0, size, size).data.some(value => value > 0);
  };
  const range = region.ownerDocument.createRange();
  const fragment = (node, box) => {
    const area = limits(box, box);
    if (!range.getClientRects) return exposed(box.getBoundingClientRect(), area) ? node.data : '';
    let value = '';
    for (const { index, 0: char } of node.data.matchAll(/./gsu)) {
      if (/\s/u.test(char)) {
        value += char;
        continue;
      }
      range.setStart(node, index);
      range.setEnd(node, index + char.length);
      if (Array.from(range.getClientRects()).some(rect => exposed(rect, area))) value += char;
    }
    return value;
  };
  let end;
  const text = node => {
    if (end && (node === end || end.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING)) return '';
    if (node.nodeType === 3) {
      let box = node.parentElement;
      if (getComputedStyle(box).visibility !== 'visible') return '';
      while (box && getComputedStyle(box).display === 'contents') box = box.parentElement;
      if (!box?.checkVisibility({ checkOpacity: true })) return '';
      return fragment(node, box);
    }
    if (node.nodeType !== 1) return '';
    if (node.matches('br')) return shown(node) ? '\n' : '';
    if (getComputedStyle(node).display !== 'contents' && !node.checkVisibility({ checkOpacity: true })) return '';
    const value = Array.from(node.childNodes, text).join('').trim();
    return value && node.matches('p,li,div') && !node.closest('dt') ? '。' + value + '。' : value;
  };
  const labels = Array.from(region.querySelectorAll('dt')).filter(node => text(node).replace(/\s+/gu, '') === '工作目录');
  if (labels.length > 1) return '';
  const [label] = labels;
  if (!label) {
    const related = /目录|路径|运行|停|修改|更改|编辑|调整|切换|选择/u;
    return Array.from(region.childNodes, text).join('').split(/(?<=。)/u).filter(part => related.test(part)).join('');
  }
  const controls = 'input,textarea,select';
  const visibleControl = node => {
    if (!shown(node)) return false;
    const area = limits(node, parentBox(node));
    return !area.unknown && exposed(node.getBoundingClientRect(), area);
  };
  const fields = controls + ',dt,dl,label,fieldset,legend,h1,h2,h3,h4,h5,h6,[role="heading"],.ui-field';
  end = Array.from(region.querySelectorAll(fields)).find(node => {
    if (label.contains(node) || !(label.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING)) return false;
    if (node.matches(controls)) return visibleControl(node);
    return !!text(node).trim() || Array.from(node.querySelectorAll(controls)).some(visibleControl);
  });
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

export function stoppedGuide(text) {
  let rest = text?.replace(/\s+/gu, '');
  if (!rest || !/(?:目录|路径)/u.test(rest)) return false;
  let instructed = false;
  while (rest) {
    const instruction = afterStop.exec(rest) ?? beforeChange.exec(rest);
    if (instruction) {
      instructed = true;
      rest = rest.slice(instruction[0].length);
      continue;
    }
    const context = /^[，,。；;！!]+/u.exec(rest) ?? deniedChange.exec(rest) ?? readOnly.exec(rest) ??
      runningState.exec(rest) ?? otherServiceAdvice.exec(rest);
    if (!context) return false;
    rest = rest.slice(context[0].length);
  }
  return instructed;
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
