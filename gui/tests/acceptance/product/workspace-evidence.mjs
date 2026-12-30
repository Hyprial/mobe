/**
 * F18.01. Read the linked control or its read-only row without logging device paths.
 * The panel can ellipsize the head. Check the rendered order of its parts and the full stored text separately.
 */
export function showsWorkspace(region, { cwd, details = false, editor }) {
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
      const left = Math.max(text.left, box.left);
      const right = Math.min(text.right, box.right);
      const top = Math.max(text.top, box.top);
      const bottom = Math.min(text.bottom, box.bottom);
      if (left >= right || top >= bottom) return false;
      if (last && (left < last.right - 0.5 || bottom <= last.top || top >= last.bottom)) return false;
      if (document.elementFromPoint((left + right) / 2, (top + bottom) / 2) !== span) return false;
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
    if (details || named.length !== 1 || named[0] !== field || (editor && editor !== field) ||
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
    && path.textContent === cwd && (!details || ordered(path));
}

export async function discardWorkspace(form, cwd, alternate) {
  const run = form.getByRole('region', { name: '本机运行', exact: true });
  const directory = () => run.getByRole('textbox', { name: '工作目录', exact: true });
  const field = directory();
  const editable = await field.count() === 1 && await field.isVisible() && await field.isEditable();
  console.log('F18.01 existing directory editable', editable);
  if (!editable) return false;
  const editor = await field.elementHandle();
  try {
    const matches = async value => {
      const current = directory();
      return await current.count() === 1 && await current.evaluate((node, pair) => node === pair.editor, { editor })
        && await run.evaluate(showsWorkspace, { cwd: value, editor });
    };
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
