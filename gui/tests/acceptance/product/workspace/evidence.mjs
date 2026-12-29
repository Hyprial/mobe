export function admitted(items, source) {
  const row = items?.[0];
  return items?.length === 1 && typeof source.joinId === 'string' && source.joinId.length > 0 &&
    row?.joinId === source.joinId && row.conversationId === source.conversationId &&
    row.organization === source.org && row.account === source.from && row.phase === 'member' && row.available === true;
}

export function rosterMatches(result, org, accounts) {
  const rows = result?.members;
  return !result?.identityError && Array.isArray(rows) && rows.length === accounts.length &&
    accounts.every(user => rows.filter(row => row.space_id === org.spaceId && row.user === user).length === 1);
}

export function targetRead(request, origin, target) {
  if (request.method() !== 'POST') return false;
  const base = origin + '/daemon/request/';
  if (request.url() === base + 'org.network') return request.postDataJSON()?.org === target.org;
  if (request.url() === base + 'orgfs.members') return request.postDataJSON()?.spaceId === target.spaceId;
  return false;
}

export function switchRejected(dropped, failed, before, current, target) {
  if (!dropped.size || dropped.size !== failed.size || [...dropped].some(request => !failed.has(request))) return false;
  const compact = text => text.replace(/\s+/g, '');
  const old = new Set(before.map(compact));
  const notices = current.map(compact);
  if (notices.some(text => /正在(?:重试|切换组织|核对组织成员资格)|切换中|即将重试/.test(text))) return false;
  return notices.some(text => {
    if (old.has(text)) return false;
    if (/^(?:切换组织失败|组织切换失败|无法切换组织|未能切换组织)(?:[，。,！!：:]|$)/.test(text)) return true;
    return text.includes(compact(target)) && /(?:无法|未能)切换(?:至|到)|切换(?:至|到).+失败/.test(text);
  });
}

export function noRepeatedRead(dropped) {
  const methods = new Set(Array.from(dropped, request => new URL(request.url()).pathname));
  return dropped.size > 0 && methods.size === dropped.size;
}

export async function recoveryStep(stage, run, report = console.error) {
  try {
    return await run();
  } catch (error) {
    report('F05.03 recovery failed at', stage);
    throw error;
  }
}

export async function confirmOriginal({ visible, selected, close, open }, report) {
  if (await recoveryStep('rejected switcher visibility', visible, report)) {
    await recoveryStep('selection before Escape', selected, report);
    await recoveryStep('dismiss rejected switcher', close, report);
  }
  await recoveryStep('reopen original switcher', open, report);
  await recoveryStep('selection after reopening', selected, report);
  await recoveryStep('dismiss reopened switcher', close, report);
}

export function matchesWrite(params, source, text) {
  return params?.conversationId === source.conversationId && params.message === text &&
    (!Object.hasOwn(params, 'from') || params.from === source.from) &&
    (!Object.hasOwn(params, 'org') || params.org === source.org);
}
