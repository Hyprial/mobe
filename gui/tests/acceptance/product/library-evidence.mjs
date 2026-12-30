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

function emptyPage(read) {
  const data = read.body?.result;
  return read.status === 200 && read.body?.ok === true &&
    Array.isArray(data?.items) && data.items.length === 0 && data.nextCursor === null;
}

const pending = read => read === null || read.pending === true;

export function libraryResult(mode, agent, reads, page, atView = reads) {
  if (page.error || page.ready) return 'FAIL';
  if (reads.some(read => read && (!libraryRequest(agent, read.params) || !pending(read) && !emptyPage(read)))) return 'FAIL';
  if (mode === 'unavailable') {
    if (reads.length || page.empty || page.loading || page.selected || !page.settings) return 'FAIL';
    if (page.stale) return 'BLOCKED';
    return page.unavailable === 1 ? 'PASS' : 'FAIL';
  }
  if (mode !== 'available') return 'BLOCKED';
  if (page.unavailable || !page.selected || page.settings) return 'FAIL';
  if (page.loading) return !page.empty && atView.some(pending) ? 'BLOCKED' : 'FAIL';
  if (page.empty !== 1 || !page.settingsLink) return 'FAIL';
  return atView.some(read => !pending(read) && emptyPage(read)) && !reads.some(pending) ? 'PASS' : 'BLOCKED';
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
