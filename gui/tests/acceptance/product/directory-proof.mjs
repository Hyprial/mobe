import { isDeepStrictEqual } from 'node:util';

export function createdLocally(created, self, targets, owner, inbox) {
  if (!owner || !inbox || !Array.isArray(targets) || self?.owner !== owner || created?.owner !== owner) return false;
  const { machine, agentId, uri } = created;
  if (typeof machine !== 'string' || !machine || machine !== machine.trim() || machine !== self.deviceId ||
      typeof agentId !== 'string' || !/^a\.[a-z2-7]{26}$/.test(agentId) || uri !== `agent:${owner}:${machine}:${agentId}`) return false;
  const local = targets.filter(t => t?.status === 'local-inbox');
  return local.length === 1 && local[0].targetKind === 'user' && local[0].deliverable === true &&
    local[0].actor === inbox && local[0].targetUri === inbox;
}

export function listedExactly(result, agentId, spaceId, expected) {
  if (!agentId || !spaceId || result?.agentId !== agentId || !Array.isArray(result.orgs)) return false;
  const rows = result.orgs.filter(row => row.spaceId === spaceId);
  return rows.length === 1 && rows[0].listed === expected && typeof expected === 'boolean';
}

function others(result, spaceId) {
  return result.orgs.filter(row => row.spaceId !== spaceId)
    .sort((a, b) => a.spaceId.localeCompare(b.spaceId));
}

export function sameOtherListings(before, after, spaceId) {
  if (!before?.agentId || !spaceId || after?.agentId !== before.agentId) return false;
  return isDeepStrictEqual(others(before, spaceId), others(after, spaceId));
}

function identities(agents) {
  return agents.map(({ agentId, uri, actor, owner, machine }) => ({ agentId, uri, actor, owner, machine }))
    .sort((a, b) => a.agentId.localeCompare(b.agentId));
}

export function onlyNewAgent(before, after, created) {
  if (!created?.uri || !created.actor || !created.owner || !created.agentId || !created.machine ||
      before.some(row => row.uri === created.uri || row.agentId === created.agentId || row.actor === created.actor)) {
    return false;
  }
  return isDeepStrictEqual(identities([...before, created]), identities(after));
}

export function currentProvider(actor, org, orgs, targets) {
  if (!actor?.id || !actor.uri || !org || !Array.isArray(orgs) || !Array.isArray(targets)) return false;
  const selected = orgs.filter(entry => entry.current);
  const space = selected[0]?.spaceId;
  if (selected.length !== 1 || !space || selected[0].org !== org || 'group-' + space !== org ||
    orgs.filter(entry => entry.org === org || entry.spaceId === space).length !== 1) return false;
  const providers = targets.filter(row => row.targetUri === actor.uri || row.agentId === actor.id);
  const [row] = providers;
  return providers.length === 1 && row.targetUri === actor.uri && row.agentId === actor.id &&
    row.displayName === 'project-helper' && Array.isArray(row.orgs) && row.orgs.includes(org);
}
