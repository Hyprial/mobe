/**
 * F18.01. Read the linked control or its read-only row without logging device paths.
 * The panel can ellipsize the head. Check the rendered order of its parts and the full stored text separately.
 */
export function showsWorkspace(region, { cwd, details = false, editor, readOnly = false }) {
  if (typeof cwd !== 'string' || !cwd || (editor && !region.contains(editor))) return false;
  function visible(node) {
    if (!node?.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }
  function exposed(node) {
    const box = node.getBoundingClientRect();
    return document.elementFromPoint((box.left + box.right) / 2, (box.top + box.bottom) / 2) === node;
  }
  function offset(length, size) {
    if (!length || length === 'none') return 0;
    return length.endsWith('%') ? parseFloat(length) * size / 100 : parseFloat(length);
  }
  function clear(color) {
    return /(?:\btransparent\b|rgba\([^)]*,\s*0(?:\.0+)?\s*\)|\/\s*0%?\s*\))/.test(color);
  }
  function paint(style) {
    const sides = ['Left', 'Top', 'Right', 'Bottom'];
    const borders = sides.map(side => parseFloat(style['border' + side + 'Width']) || 0);
    const edges = borders.map((size, i) => clear(style['border' + sides[i] + 'Color']) ? 0 : size);
    const fill = !clear(style.backgroundColor) || (style.backgroundImage && style.backgroundImage !== 'none');
    const shadows = [];
    for (const shadow of (style.boxShadow || '').split(/,(?![^(]*\))/)) {
      if (!shadow.includes('inset') || clear(shadow)) continue;
      const lengths = shadow.replace(/\([^)]*\)/g, '').match(/-?(?:\d*\.)?\d+(?:px)?/g) ?? [];
      const [x, y, blur = 0, spread = 0] = lengths.map(parseFloat);
      const extent = spread + blur;
      shadows.push([extent + x, extent + y, extent - x, extent - y]);
    }
    function painted(box, x, y) {
      const distances = [x - box.left, y - box.top, box.right - x, box.bottom - y];
      if (distances.some(distance => distance < 0)) return false;
      if (fill || edges.some((size, i) => distances[i] < size)) return true;
      const inner = distances.map((distance, i) => distance - borders[i]);
      return inner.every(distance => distance >= 0) && shadows.some(widths =>
        widths.some((size, i) => inner[i] < size));
    }
    return { borders, painted, fill, empty: !fill && !edges.some(Boolean) && !shadows.length };
  }
  function covers(path) {
    const layers = [];
    const transparent = new Set();
    const hosts = [];
    const cell = path.closest('dd');
    const scope = cell?.parentElement?.matches('div') ? cell.parentElement : cell ?? path;
    for (const node of [scope, ...scope.querySelectorAll('*')]) {
      for (const pseudo of [null, '::before', '::after']) {
        const style = getComputedStyle(node, pseudo);
        if (pseudo && (!style.content || ['none', 'normal'].includes(style.content))) continue;
        if (style.position !== 'absolute' && style.position !== 'fixed') continue;
        if (style.display === 'none' || style.visibility === 'hidden' || Number(style.zIndex) < 0) continue;
        const { borders, painted, fill, empty } = paint(style);
        const invisible = style.opacity === '0';
        if (!pseudo) {
          if ((invisible || !fill) && node.matches(':is(span,i,b,div,em):empty')) transparent.add(node);
          if (!invisible && !empty && visible(node)) layers.push({ node, box: node.getBoundingClientRect(), painted });
          continue;
        }
        const passes = style.pointerEvents !== 'none' && (invisible || (!fill && style.content === '""'));
        if (!passes && (invisible || empty)) continue;
        const parent = getComputedStyle(node).position === 'static' ? node.offsetParent : node;
        const base = style.position === 'fixed' ? null : parent?.getBoundingClientRect();
        const matrix = style.transform && style.transform !== 'none' ? new DOMMatrixReadOnly(style.transform) : null;
        const [x, y] = (style.translate || 'none').split(/\s+/);
        const outer = style.boxSizing === 'border-box';
        const width = parseFloat(style.width) + (outer ? 0 : borders[0] + borders[2]);
        const height = parseFloat(style.height) + (outer ? 0 : borders[1] + borders[3]);
        const left = (base ? base.left + parent.clientLeft : 0) + parseFloat(style.left) +
          (parseFloat(style.marginLeft) || 0) + (matrix?.m41 ?? 0) + offset(x, width);
        const top = (base ? base.top + parent.clientTop : 0) + parseFloat(style.top) +
          (parseFloat(style.marginTop) || 0) + (matrix?.m42 ?? 0) + offset(y, height);
        const right = left + width;
        const bottom = top + height;
        const box = [left, right, top, bottom].every(Number.isFinite)
          ? { left, right, top, bottom } : node.getBoundingClientRect();
        if (passes) hosts.push({ node, box, owner: node.getBoundingClientRect() });
        if (!invisible && !empty) layers.push({ painted, box });
      }
    }
    return (span, x, y) => {
      if (layers.some(({ node, box, painted }) => !node?.contains(span) && painted(box, x, y))) return false;
      const hit = document.elementFromPoint(x, y);
      if (hit === span) return true;
      const overlapsPixel = box => box.left < x + 1 && x < box.right && box.top < y + 1 && y < box.bottom;
      const outside = box => x < box.left || x >= box.right || y < box.top || y >= box.bottom;
      const decoration = element => transparent.has(element) || hosts.some(({ node, box, owner }) =>
        element === node && overlapsPixel(box) && (node.contains(span) || outside(owner)));
      return decoration(hit) && document.elementsFromPoint(x, y).find(element =>
        element === span || !decoration(element)) === span;
    };
  }
  function ordered(path) {
    const hits = covers(path);
    const walker = document.createTreeWalker(path, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    const segments = new Intl.Segmenter(undefined, { granularity: 'grapheme' });
    const suffix = cwd.match(/[^\\/]+[\\/]+[^\\/]+[\\/]*$/)?.[0];
    let last;
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!node.length) continue;
      const span = node.parentElement;
      const box = span.getBoundingClientRect();
      const style = getComputedStyle(span);
      const tail = span.nextElementSibling;
      const head = details && span.parentElement === path && path.matches('.agent-panel__path') &&
        span === path.firstElementChild && span.matches('.agent-panel__path-head') &&
        tail?.matches('.agent-panel__path-tail') && suffix && tail.textContent.endsWith(suffix) &&
        span.textContent + tail.textContent === cwd && style.textOverflow === 'ellipsis' &&
        style.overflowX === 'hidden' && style.whiteSpace === 'nowrap';
      range.selectNodeContents(node);
      const text = range.getBoundingClientRect();
      const right = head ? Math.min(text.right, box.right) : text.right;
      if (head && text.right > right && !hits(span, (box.left + box.right) / 2, (box.top + box.bottom) / 2)) return false;
      if (text.left >= right || text.top >= text.bottom || text.left < box.left - 0.5 || right > box.right + 0.5) return false;
      if (last && (text.left < last.right - 0.5 || text.bottom <= last.top || text.top >= last.bottom)) return false;
      for (const { index, segment } of segments.segment(node.data)) {
        range.setStart(node, index);
        range.setEnd(node, index + segment.length);
        const glyph = range.getBoundingClientRect();
        if (head && glyph.right > right) continue;
        const end = Math.min(glyph.right, right);
        if (glyph.left >= end || glyph.top >= glyph.bottom) return false;
        const dx = Math.min(1.5, (end - glyph.left) / 3);
        const dy = Math.min(2, (glyph.bottom - glyph.top) / 4);
        for (const x of [glyph.left + dx, (glyph.left + end) / 2, end - dx]) {
          for (const y of [glyph.top + dy, (glyph.top + glyph.bottom) / 2, glyph.bottom - dy]) {
            if (!hits(span, x, y)) return false;
          }
        }
      }
      last = { right, top: text.top, bottom: text.bottom };
    }
    return !!last;
  }
  const title = '工作目录';
  const labels = [...region.querySelectorAll('label, dt')].filter(node =>
    node.textContent.trim() === title && visible(node));
  if (labels.length !== 1) return false;
  const [label] = labels;
  const controls = 'input, textarea, select, [role="textbox"], [contenteditable="true"]';
  const named = [...region.querySelectorAll(controls)].filter(node => visible(node)
    && (node === label.control || node.getAttribute('aria-label')?.trim() === title
      || node.getAttribute('aria-labelledby')?.split(/\s+/).some(id =>
        document.getElementById(id)?.textContent.trim() === title)));
  if (label.localName === 'label') {
    const field = label.control;
    if (details || readOnly || named.length !== 1 || named[0] !== field || (editor && editor !== field) ||
      field.localName !== 'input' || field.type !== 'text' || field.value !== cwd) return false;
    const refs = field.getAttribute('aria-labelledby')?.trim().split(/\s+/) ?? [];
    const name = refs.map(id => document.getElementById(id)?.textContent.trim()).filter(Boolean).join(' ')
      || field.getAttribute('aria-label')?.trim();
    if (name && name !== title) return false;
    field.scrollIntoView?.({ block: 'nearest', inline: 'nearest', behavior: 'instant' });
    return exposed(field) && ordered(label);
  }
  if (editor || named.length) return false;
  const row = label.nextElementSibling;
  if (row?.localName !== 'dd' || !visible(row) || row.querySelector(controls)) return false;
  const paths = details ? row.querySelectorAll('.agent-panel__path') : [row];
  if (paths.length !== 1) return false;
  const [path] = paths;
  path.scrollIntoView?.({ block: 'nearest', inline: 'nearest', behavior: 'instant' });
  return ordered(label) && visible(path) && [...path.querySelectorAll('*')].every(node => !node.textContent || visible(node))
    && path.textContent === cwd && ordered(path);
}

const localRun = form => form.getByRole('region', { name: '本机运行', exact: true });
const directory = region => region.getByRole('textbox', { name: '工作目录', exact: true });

export async function readWorkspace(form, cwd, { details = false, original } = {}) {
  const region = details ? form : localRun(form);
  if (await region.count() !== 1) return false;
  const field = directory(region);
  const count = await field.count();
  if (!count) return !original && region.evaluate(showsWorkspace, { cwd, details, readOnly: true });
  if (count !== 1 || details) return false;
  const editor = original ?? await field.elementHandle();
  try {
    return !!editor && await field.evaluate((node, pair) => node === pair.editor, { editor })
      && await region.evaluate(showsWorkspace, { cwd, editor });
  } finally {
    if (!original) await editor?.dispose();
  }
}

export async function discardWorkspace(form, cwd, alternate) {
  const run = localRun(form);
  if (await run.count() !== 1) return false;
  const field = directory(run);
  const editable = await field.count() === 1 && await field.isVisible() && await field.isEditable();
  console.log('F18.01 existing directory editable', editable);
  if (!editable) return false;
  const editor = await field.elementHandle();
  try {
    const matches = value => readWorkspace(form, value, { original: editor });
    if (!await matches(cwd)) return false;
    await editor.fill(alternate);
    if (!await matches(alternate)) return false;
    const discard = form.getByRole('button', { name: '放弃改动', exact: true });
    await discard.click();
    await discard.waitFor({ state: 'hidden' });
    return await matches(cwd);
  } finally {
    await editor.dispose();
  }
}
