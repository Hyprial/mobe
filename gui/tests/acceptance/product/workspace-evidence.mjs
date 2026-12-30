/** F18.01. Read the labelled control or its read-only row without logging device paths. */
export function showsWorkspace(region, { cwd, details = false }) {
  if (typeof cwd !== 'string' || !cwd) return false;
  function visible(node) {
    if (!node?.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }
  const labels = [...region.querySelectorAll('label, dt')].filter(node =>
    node.textContent.trim() === '工作目录' && visible(node));
  if (labels.length !== 1) return false;
  const [label] = labels;
  if (label.localName === 'label') {
    const field = label.control;
    return !details && field?.localName === 'input' && field.type === 'text'
      && region.contains(field) && visible(field) && field.value === cwd;
  }
  const row = label.nextElementSibling;
  if (row?.localName !== 'dd' || !visible(row)) return false;
  const paths = details ? row.querySelectorAll('.agent-panel__path') : [row];
  if (paths.length !== 1) return false;
  const [path] = paths;
  return visible(path) && [...path.querySelectorAll('*')].every(visible) && path.textContent === cwd;
}
