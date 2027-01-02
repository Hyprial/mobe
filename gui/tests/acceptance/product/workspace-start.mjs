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
  const active = value => value && value !== 'none';
  const projection = node => {
    const zoom = node.currentCSSZoom ?? 1;
    let matrix;
    for (let ancestor = node; ancestor; ancestor = ancestor.parentElement) {
      const css = getComputedStyle(ancestor);
      if (![css.transform, css.rotate, css.scale].some(active)) continue;
      const layer = new DOMMatrix();
      if (active(css.rotate)) {
        const parts = css.rotate.split(/\s+/u);
        const angle = number(parts.pop());
        const axes = { x: [1, 0, 0], y: [0, 1, 0], z: [0, 0, 1] };
        const axis = parts.length === 3 ? parts.map(Number) : axes[parts[0] ?? 'z'];
        layer.rotateAxisAngleSelf(...axis, angle);
      }
      if (active(css.scale)) {
        const [x, y = x, z = 1] = css.scale.split(/\s+/u).map(Number);
        layer.scaleSelf(x, y, z);
      }
      if (active(css.transform)) layer.multiplySelf(new DOMMatrixReadOnly(css.transform));
      matrix = matrix ? layer.multiply(matrix) : layer;
    }
    if (!matrix) return { a: zoom, b: 0, c: 0, d: zoom };
    const { a, b, c, d } = matrix.scale(zoom);
    return { a, b, c, d };
  };
  const referenceBox = (node, frame = 'border-box', scrollport = false) => {
    const bounds = node.getBoundingClientRect();
    const style = getComputedStyle(node);
    const { a, b, c, d } = projection(node);
    const border = side => number(style['border' + side + 'Width']);
    const padding = side => number(style['padding' + side]);
    const extent = (size, first, last, offset) => {
      const value = number(style[size]);
      if (style.boxSizing === 'border-box') return value;
      const outer = value + padding(first) + padding(last) + border(first) + border(last);
      return outer + Math.max(0, offset - Math.round(outer));
    };
    const width = !c && a ? bounds.width / Math.abs(a) : !d && b ? bounds.height / Math.abs(b) :
      extent('width', 'Left', 'Right', node.offsetWidth);
    const height = !b && d ? bounds.height / Math.abs(d) : !a && c ? bounds.width / Math.abs(c) :
      extent('height', 'Top', 'Bottom', node.offsetHeight);
    const edge = side => {
      if (frame === 'margin-box') return -number(style['margin' + side]);
      if (frame === 'content-box' || frame === 'fill-box') return border(side) + padding(side);
      return frame === 'padding-box' ? border(side) : 0;
    };
    let left = edge('Left'), top = edge('Top');
    let innerWidth = width - left - edge('Right');
    let innerHeight = height - top - edge('Bottom');
    if (scrollport) {
      const gutterX = Math.max(0, Math.round(innerWidth) - node.clientWidth);
      const gutterY = Math.max(0, Math.round(innerHeight) - node.clientHeight);
      left += Math.min(gutterX, Math.max(0, node.clientLeft - Math.round(left)));
      top += Math.min(gutterY, Math.max(0, node.clientTop - Math.round(top)));
      innerWidth -= gutterX;
      innerHeight -= gutterY;
    }
    const e = bounds.left + bounds.width / 2 + a * (left - width / 2) + c * (top - height / 2);
    const f = bounds.top + bounds.height / 2 + b * (left - width / 2) + d * (top - height / 2);
    return {
      matrix: { a, b, c, d, e, f }, width: Math.max(0, innerWidth), height: Math.max(0, innerHeight),
      borderWidth: width, borderHeight: height, left, top,
    };
  };
  const restrict = (area, frame, left, top, right, bottom, horizontal = true, vertical = true) => {
    const matrix = area.inverse ? area.inverse.multiply(frame.matrix) : frame.matrix;
    const { a, b, c, d, e, f } = matrix;
    if (Math.abs(b) > 1e-10 || Math.abs(c) > 1e-10) {
      area.masks.push({ matrix, left, top, right, bottom, horizontal, vertical });
      return;
    }
    if (horizontal) {
      area.left = Math.max(area.left, e + a * (a < 0 ? right : left));
      area.right = Math.min(area.right, e + a * (a < 0 ? left : right));
    }
    if (vertical) {
      area.top = Math.max(area.top, f + d * (d < 0 ? bottom : top));
      area.bottom = Math.min(area.bottom, f + d * (d < 0 ? top : bottom));
    }
  };
  const distance = (value, size) => value.endsWith('%') ? parseFloat(value) * size / 100 : parseFloat(value);
  const projectedMask = (shape, frame, rule = 'nonzero') => {
    const outline = new Path2D();
    outline.addPath(shape, frame.matrix);
    return { outline, rule };
  };
  const roundedBox = (node, frame, extra = 0) => {
    const style = getComputedStyle(node);
    const { borderWidth, borderHeight, left, top, width, height } = frame;
    const right = borderWidth - left - width, bottom = borderHeight - top - height;
    const corners = ['TopLeft', 'TopRight', 'BottomRight', 'BottomLeft'].map(corner => {
      const [x, y = x] = (style['border' + corner + 'Radius'] || '0').split(/\s+/u);
      return { x: distance(x, borderWidth), y: distance(y, borderHeight) };
    });
    const [tl, tr, br, bl] = corners;
    const fit = (size, sum) => sum > size ? size / sum : 1;
    const scale = Math.min(fit(borderWidth, tl.x + tr.x), fit(borderWidth, bl.x + br.x),
      fit(borderHeight, tl.y + bl.y), fit(borderHeight, tr.y + br.y));
    const inner = (value, offset) => value ? Math.max(0, value * scale - offset + extra) : 0;
    const radii = corners.map(({ x, y }, i) => ({
      x: inner(x, i === 0 || i === 3 ? left : right),
      y: inner(y, i < 2 ? top : bottom),
    }));
    if (!radii.some(point => point.x && point.y)) return null;
    const shape = new Path2D();
    shape.roundRect(-extra, -extra, width + 2 * extra, height + 2 * extra, radii);
    return projectedMask(shape, frame);
  };
  const outline = (frame, path) => {
    const { width, height } = frame;
    const vector = /^path\((?:(evenodd|nonzero),\s*)?"([^"]+)"\)$/u.exec(path);
    const shape = vector ? new Path2D(vector[2]) : new Path2D();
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
    } else if (!vector) return null;
    return projectedMask(shape, frame, vector?.[1] ?? polygon?.[1]);
  };
  const applyMask = (area, mask) => {
    if (!mask) area.unknown = true;
    else if (area.inverse) {
      const outline = new Path2D();
      outline.addPath(mask.outline, area.inverse);
      area.masks.push({ outline, rule: mask.rule });
    } else area.masks.push(mask);
  };
  const crop = (area, node, path) => {
    if (!geometry.has(node)) {
      const ref = /(?:^|\s+)((?:margin|border|padding|content|fill|stroke|view)-box)$/u.exec(path);
      const frame = referenceBox(node, ref?.[1]);
      const clip = ref ? path.slice(0, ref.index) : path;
      const inset = /^inset\((?!.*round)([^()]+)\)$/u.exec(clip);
      if (!clip) {
        const mask = roundedBox(node, frame);
        geometry.set(node, mask ? { mask } : { frame, edges: [0, 0, frame.width, frame.height] });
      } else if (inset) {
        const [top, right = top, bottom = top, left = right] = inset[1].trim().split(/\s+/u);
        const { width, height } = frame;
        const edges = [distance(left, width), distance(top, height), width - distance(right, width), height - distance(bottom, height)];
        geometry.set(node, { frame, edges });
      } else geometry.set(node, { mask: outline(frame, clip) });
    }
    const { mask, frame, edges } = geometry.get(node);
    if (edges) restrict(area, frame, ...edges);
    else applyMask(area, mask);
  };
  const limits = (node, container) => {
    const { a, b, c, d } = projection(node);
    const inverse = b || c ? DOMMatrix.fromMatrix({ a, b, c, d }).inverse() : null;
    const area = { left: -Infinity, top: -Infinity, right: Infinity, bottom: Infinity, masks: [], inverse };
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
      if (clipX && clipY && extendX === extendY) {
        const frame = referenceBox(box, extendX ? boxType : 'padding-box');
        const mask = roundedBox(box, frame, extendX ? amount : 0);
        if (mask) applyMask(area, mask);
      }
      if (clipX) {
        const frame = referenceBox(box, extendX ? boxType : 'padding-box', !extendX);
        const extra = extendX ? amount : 0;
        restrict(area, frame, -extra, 0, frame.width + extra, 0, true, false);
      }
      if (clipY) {
        const frame = referenceBox(box, extendY ? boxType : 'padding-box', !extendY);
        const extra = extendY ? amount : 0;
        restrict(area, frame, 0, -extra, 0, frame.height + extra, false, true);
      }
    }
    return area;
  };
  const clipMask = (canvas, mask) => {
    if (mask.outline) return canvas.clip(mask.outline, mask.rule);
    const transform = canvas.getTransform();
    const { a, b, c, d, e, f } = mask.matrix;
    canvas.transform(a, b, c, d, e, f);
    const inverse = canvas.getTransform().inverse();
    const { width, height } = canvas.canvas;
    const corners = [[0, 0], [width, 0], [0, height], [width, height]].map(([x, y]) => inverse.transformPoint({ x, y }));
    const xs = corners.map(point => point.x), ys = corners.map(point => point.y);
    const left = mask.horizontal ? mask.left : Math.min(...xs);
    const right = mask.horizontal ? mask.right : Math.max(...xs);
    const top = mask.vertical ? mask.top : Math.min(...ys);
    const bottom = mask.vertical ? mask.bottom : Math.max(...ys);
    canvas.beginPath();
    canvas.rect(left, top, Math.max(0, right - left), Math.max(0, bottom - top));
    canvas.clip();
    canvas.setTransform(transform);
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
    for (const mask of area.masks) clipMask(canvas, mask);
    canvas.fillRect(left, top, right - left, bottom - top);
    canvas.restore();
    return canvas.getImageData(0, 0, size, size).data.some(value => value > 0);
  };
  const localRect = (inverse, rect, width, height) => {
    const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
    const center = inverse.transformPoint({ x, y });
    return { left: center.x - width / 2, top: center.y - height / 2, right: center.x + width / 2, bottom: center.y + height / 2 };
  };
  const range = region.ownerDocument.createRange();
  const characterRect = (rect, inverse) => {
    if (!inverse) return rect;
    const { a, b, c, d } = inverse.inverse();
    const caret = range.cloneRange();
    caret.collapse(true);
    const line = caret.getBoundingClientRect();
    const width = Math.hypot(rect.width - line.width, rect.height - line.height) / Math.hypot(a, b);
    const height = Math.hypot(line.width, line.height) / Math.hypot(c, d);
    return localRect(inverse, rect, width, height);
  };
  const fragment = (node, box, evidence) => {
    const area = limits(box, box);
    if (area.unknown && node.data.trim()) {
      if (evidence) evidence.uncertain = true;
      return '';
    }
    if (!range.getClientRects) return exposed(box.getBoundingClientRect(), area) ? node.data : '';
    let value = '';
    for (const { index, 0: char } of node.data.matchAll(/./gsu)) {
      if (/\s/u.test(char)) {
        value += char;
        continue;
      }
      range.setStart(node, index);
      range.setEnd(node, index + char.length);
      if (Array.from(range.getClientRects()).some(rect => exposed(characterRect(rect, area.inverse), area))) value += char;
    }
    return value;
  };
  let end;
  const text = (node, evidence) => {
    if (end && (node === end || end.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING)) return '';
    if (node.nodeType === 3) {
      let box = node.parentElement;
      if (getComputedStyle(box).visibility !== 'visible') return '';
      while (box && getComputedStyle(box).display === 'contents') box = box.parentElement;
      if (!box?.checkVisibility({ checkOpacity: true })) return '';
      return fragment(node, box, evidence);
    }
    if (node.nodeType !== 1) return '';
    if (node.matches('br')) return shown(node) ? '\n' : '';
    if (getComputedStyle(node).display !== 'contents' && !node.checkVisibility({ checkOpacity: true })) return '';
    const value = Array.from(node.childNodes, child => text(child, evidence)).join('').trim();
    return value && node.matches('p,li,div') && !node.closest('dt') ? '。' + value + '。' : value;
  };
  const read = nodes => {
    const evidence = { uncertain: false };
    const words = Array.from(nodes, node => text(node, evidence)).join('');
    return evidence.uncertain ? '' : words;
  };
  const labels = Array.from(region.querySelectorAll('dt')).filter(node => text(node).replace(/\s+/gu, '') === '工作目录');
  if (labels.length > 1) return '';
  const [label] = labels;
  if (!label) {
    const related = /目录|路径|运行|停|修改|更改|编辑|调整|切换|选择/u;
    return read(region.childNodes).split(/(?<=。)/u).filter(part => related.test(part)).join('');
  }
  const controls = 'input,textarea,select';
  const visibleControl = node => {
    if (!shown(node)) return false;
    const area = limits(node, parentBox(node));
    if (area.unknown) return false;
    const rect = node.getBoundingClientRect();
    if (!area.inverse) return exposed(rect, area);
    const { width, height } = referenceBox(node);
    return exposed(localRect(area.inverse, rect, width, height), area);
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
  return read(description);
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
