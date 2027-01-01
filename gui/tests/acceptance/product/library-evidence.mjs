const method = 'agent.library.list';

function access(catalog) {
  if (!Array.isArray(catalog?.methods) || !catalog.methods.length ||
    !catalog.methods.every(row => typeof row?.name === 'string' && row.name)) return null;
  const rows = catalog.methods.filter(row => row.name === method);
  if (!rows.length) return 'absent';
  if (rows.length !== 1) return null;
  const [item] = rows;
  if (item.state === 'unsupported' && item.reason === 'DECLARED_ONLY' && item.callable === false) return 'unavailable';
  if (item.state === 'available' && item.callable === true && item.reason == null) return 'available';
  return null;
}

export function libraryMode(daemon, session) {
  const original = access(daemon);
  const tab = access(session);
  if (original === 'unavailable' && (tab === original || tab === 'absent')) return original;
  return original === 'available' && tab === original ? original : null;
}

export function libraryRequest(agent, params) {
  const target = params?.name;
  const limit = params?.limit;
  if (limit !== undefined && (!Number.isInteger(limit) || limit < 1 || limit > 100)) return false;
  return typeof target === 'string' && target.length > 0 && [agent.agentId, agent.uri].includes(target) &&
    Object.keys(params).every(key => key === 'name' || key === 'limit');
}

export function receiptId({ body, requestIdHeader }) {
  return typeof body?.requestId === 'string' && body.requestId.length ? body.requestId : requestIdHeader;
}

function successful(read, expectedMethod) {
  const { body, expectedDigest, digest } = read;
  const requestId = receiptId(read);
  return read.status === 200 && body?.schemaVersion === 1 && body.ok === true && body.method === expectedMethod &&
    body.dispatch === 'dispatched' && typeof requestId === 'string' && requestId.length > 0 &&
    (!expectedDigest || expectedDigest === digest);
}

function emptyPage(read) {
  const data = read.body?.result;
  return successful(read, method) && Array.isArray(data?.items) && data.items.length === 0 && data.nextCursor === null;
}

export function originalAccess({ agent, reference }, { platform, model }, cell) {
  const uri = agent?.uri;
  if (!uri || !reference?.cellId || cell?.cellId !== reference.cellId ||
      !Number.isSafeInteger(reference.revision) || cell.revision !== reference.revision ||
      !Array.isArray(cell.members)) return false;
  const only = (role, ref) => cell.members.filter(row => row?.role === role).length === 1 &&
    cell.members.some(row => row?.role === role && row.ref === ref);
  const params = cell.params?.['cell.members'];
  return only('harness', uri) && only('adapter', platform) &&
    params?.[uri]?.model === model && params?.[platform]?.adapter === platform;
}

export function accessReceipt(fixture, expected, read) {
  return successful(read, 'agent.cell.get') && read.body.result?.ok === true &&
    originalAccess(fixture, expected, read.body.result.cell);
}

const pending = read => read === null || read.pending === true;

export function libraryConflict(page) {
  return page.error || page.ready || page.short || page.refused || page.unconfigured ||
    page.selected && page.settings || page.empty > 1 ||
    page.empty && (page.loading || page.unavailable || page.inlineUnavailable);
}

export function libraryResult(mode, agent, reads, page, atView = reads) {
  if (libraryConflict(page)) return 'FAIL';
  if (reads.some(read => read && (!libraryRequest(agent, read.params) || !pending(read) && !emptyPage(read)))) return 'FAIL';
  if (mode === 'unavailable') {
    if (reads.length || page.empty || page.loading || page.selected || !page.settings) return 'FAIL';
    if (page.stale) return 'BLOCKED';
    return page.unavailable === 1 ? 'PASS' : 'FAIL';
  }
  if (mode !== 'available') return 'BLOCKED';
  if (page.unavailable || page.inlineUnavailable || !page.selected || page.settings) return 'FAIL';
  if (page.loading) return !page.empty && atView.some(pending) ? 'BLOCKED' : 'FAIL';
  if (page.empty !== 1 || !page.settingsLink) return 'FAIL';
  return atView.some(read => !pending(read) && emptyPage(read)) && !reads.some(pending) ? 'PASS' : 'BLOCKED';
}

export function libraryView(info, select) {
  const doc = info.ownerDocument;
  function visible(node) {
    if (!node.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
    const bounds = node.getBoundingClientRect();
    return bounds.width > 0 && bounds.height > 0;
  }
  const strings = new Map();
  function content(node) {
    if (node.nodeType === 3) return node.textContent;
    if (!strings.has(node)) {
      const value = node.nodeType === 1 && visible(node) ? Array.from(node.childNodes, content).join('') : '';
      strings.set(node, value);
    }
    return strings.get(node);
  }
  const text = node => content(node).trim().replace(/\s+/g, ' ');
  const shown = (scope, selector) => Array.from(scope.querySelectorAll(selector)).filter(visible);
  const panel = shown(info, '*');
  const matches = label => panel.filter(node => text(node) === label &&
    !Array.from(node.children).some(child => visible(child) && text(child) === label));
  const named = (selector, label) => shown(info, selector)
    .filter(node => (node.getAttribute('aria-label') || text(node)) === label);
  const selected = label => {
    const tabs = named('[role="tab"]', label);
    return tabs.length === 1 && tabs[0].getAttribute('aria-selected') === 'true';
  };
  const links = named('button,[role="button"]', '运行设置');
  const headings = matches('暂无资料');
  const directions = matches('请在运行设置中选择资料库。');
  const together = matches('暂无资料，请在运行设置中选择资料库。');
  const owner = node => node?.closest('.ui-state,[role="status"]');
  const state = owner(headings[0]);
  const split = headings.length === 1 && directions.length === 1 && state && state !== info && info.contains(state) &&
    owner(directions[0]) === state && !!(headings[0].compareDocumentPosition(directions[0]) & 4);
  const container = split ? state : owner(together[0]);
  const enabled = links.length === 1 && container && container !== info && info.contains(container) &&
    owner(links[0]) === container && !links[0].matches(':disabled') && !links[0].closest('[aria-disabled="true"]');
  const messages = shown(doc, '.toast-host .toast-text');
  const contains = value => panel.some(node => text(node).includes(value)) ||
    messages.some(node => text(node).includes(value));
  const result = {
    loading: matches('正在读取资料').length > 0,
    short: (headings.length > 0 || directions.length > 0) && !split,
    unconfigured: ['资料库未配置', '未配置资料库', '未选择资料库'].some(contains),
    refused: ['无权访问资料库', '暂无权限访问资料库', '资料库访问受限', '没有权限查看资料库'].some(contains),
    inlineUnavailable: panel.some(node => text(node) === '资料库暂不可用。'),
    settingsLink: !!enabled,
    unavailable: messages.filter(node => text(node) === '资料库暂不可用。').length,
    empty: together.length + Number(!!split),
    selected: selected('资料库'), settings: selected('设置'),
    ready: shown(info, '[role="list"][aria-label="资料库"],ul[aria-label="资料库"],ol[aria-label="资料库"]').length > 0 ||
      contains('资料库已同步'),
    error: matches('还没有资料').length > 0 || contains('资料读取失败') || contains('资料库读取失败'),
  };
  if (select !== 'settings') return result;
  const eligible = result.selected && result.empty === 1 && result.settingsLink && !result.settings && !result.loading &&
    !result.short && !result.error && !result.ready && !result.unavailable && !result.inlineUnavailable &&
    !result.refused && !result.unconfigured;
  return { view: result, control: eligible ? links[0] : null };
}

export function panelAccess(expected, fields) {
  const { platform, credentials, model } = fields;
  if (platform.length !== 1 || platform[0] !== expected.platform ||
    credentials.length !== 1 || credentials[0] !== '网关账号') return 'FAIL';
  if (!model.length) return 'BLOCKED';
  return model.length === 1 && model[0] === expected.model ? 'PASS' : 'FAIL';
}

export function accessNames(expected, fields) {
  const { model, platform } = expected;
  return Boolean(model && platform && fields.title.length === 1 && fields.title[0] === platform &&
    fields.route.length === 1 && fields.route[0].split(' · ')[0] === platform &&
    fields.summary.length === 1 && fields.summary[0].split(' · ')[1] === model);
}

export function observeSecret(secret) {
  let found = false;
  const fields = () => document.querySelectorAll('input,textarea');
  const scan = () => {
    found ||= Array.from(fields()).some(field => field.value.includes(secret));
  };
  const inspect = () => {
    const body = document.body;
    found ||= body.innerHTML.includes(secret) || body.textContent.includes(secret) ||
      Boolean(body.innerText?.includes(secret));
    scan();
  };
  const observer = new MutationObserver(inspect);
  observer.observe(document.body, { childList: true, attributes: true, characterData: true, subtree: true });
  let handle;
  const tick = () => {
    scan();
    if (!found) handle = requestAnimationFrame(tick);
  };
  inspect();
  tick();
  return {
    exposed: () => { inspect(); return found; },
    stop: () => { observer.disconnect(); cancelAnimationFrame(handle); },
  };
}
