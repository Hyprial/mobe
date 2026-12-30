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
  function ordered(path) {
    const walker = document.createTreeWalker(path, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    let last;
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!node.textContent) continue;
      const span = node.parentElement;
      const box = span.getBoundingClientRect();
      range.selectNodeContents(node);
      const text = range.getBoundingClientRect();
      const style = getComputedStyle(span);
      const head = details && span.parentElement === path && span === path.firstElementChild &&
        span.matches('.agent-panel__path-head') && span.nextElementSibling?.matches('.agent-panel__path-tail') &&
        style.textOverflow === 'ellipsis' && style.overflowX === 'hidden' && style.whiteSpace === 'nowrap';
      const left = text.left;
      const right = head ? Math.min(text.right, box.right) : text.right;
      const { top, bottom } = text;
      if (left >= right || top >= bottom || left < box.left - 0.5 || right > box.right + 0.5) return false;
      if (last && (left < last.right - 0.5 || bottom <= last.top || top >= last.bottom)) return false;
      const dx = Math.min(1.5, (right - left) / 4);
      const dy = Math.min(2, (bottom - top) / 4);
      for (const x of [left + dx, (left + right) / 2, right - dx]) {
        for (const y of [top + dy, (top + bottom) / 2, bottom - dy]) {
          if (document.elementFromPoint(x, y) !== span) return false;
        }
      }
      last = { right, top, bottom };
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
  return ordered(label) && visible(path) && [...path.querySelectorAll('*')].every(visible)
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
