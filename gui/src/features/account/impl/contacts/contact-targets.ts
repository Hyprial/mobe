import { isCanonicalUserUri } from '../../../../lib/user-address';
import type { ManagedAgentView } from '../../../../state/agent-selectors';
import { agentDirectoryOf, directoryRowToView, type AgentsApi } from '../../../agents';
import { isCanonicalAgentUri } from '../../../chat-channels';
import type { OrgDetail, OrgDomainSnapshot } from '../../../org';

export interface AgentTarget {
  readonly targetUri: string;
  readonly deliverable: boolean;
  readonly agentId?: string | null;
  readonly targetKind?: string;
  readonly actor?: string | null;
  readonly orgs?: readonly string[];
  readonly status?: string;
}

export type AgentTargets = ReadonlyMap<string, AgentTarget> | null;

function duplicates(values: readonly string[]) {
  const seen = new Set<string>();
  const conflicts = new Set<string>();
  for (const value of values) {
    if (seen.has(value)) conflicts.add(value);
    seen.add(value);
  }
  return conflicts;
}

export function uniqueAgentTargets(rows: readonly AgentTarget[]) {
  const id = (row: AgentTarget) => row.agentId ?? row.targetUri.split(':').at(-1)!;
  const repeatedIds = duplicates(rows.map(id));
  const sharedAddresses = duplicates(rows.map(row => row.targetUri));
  const targets = new Map<string, AgentTarget>();
  for (const row of rows) {
    if (!isCanonicalAgentUri(row.targetUri) || row.deliverable !== true || !id(row)) continue;
    if (row.targetKind !== undefined && row.targetKind !== 'agent') continue;
    if (row.actor !== undefined && row.actor !== row.targetUri) continue;
    if (repeatedIds.has(id(row)) || sharedAddresses.has(row.targetUri)) continue;
    if (row.status && !['online', 'unknown'].includes(row.status)) continue;
    targets.set(id(row), row);
  }
  return targets;
}

export function agentAddress(view: ManagedAgentView, targets: AgentTargets, orgId: string | null) {
  if (view.deleting || view.notRunning || (!view.remote && view.availability !== 'available')) return null;
  if (!targets) return undefined;
  const target = targets.get(view.agentId ?? view.id);
  if (!target) return null;
  if (view.remote || target.orgs?.length) {
    if (!orgId || !target.orgs?.includes(orgId)) return null;
  }
  const [, owner, device, key] = target.targetUri.split(':');
  if (owner !== view.ownerLabel.replace(/^user:/, '') || device !== view.host) return null;
  if (view.remote && key !== view.agentId) return null;
  if (!view.remote && target.targetUri !== view.id && key !== view.id) return null;
  return target.targetUri;
}

export function memberAddresses(detail: OrgDetail, owner: string | null) {
  const people = detail.people ?? [];
  const accounts = duplicates(people.map(person => person.account));
  const addresses = duplicates(people.flatMap(person => person.chatTargetId ? [person.chatTargetId] : []));
  const targets = new Map<string, string>();
  if (!verifiedSelf(detail, owner)) return targets;
  for (const person of people) {
    const uri = person.chatTargetId;
    if (person.isMe || !person.account || !isCanonicalUserUri(uri)) continue;
    if (accounts.has(person.account) || addresses.has(uri)) continue;
    targets.set(person.id, uri);
  }
  return targets;
}

export async function checkLocalAgent(api: AgentsApi | undefined, id: string, uri: string) {
  const store = agentDirectoryOf(api);
  if (!store) return false;
  await store.refresh();
  const fresh = store.getSnapshot();
  if (fresh.status !== 'ready' || fresh.error !== undefined) return false;
  const matches = fresh.rows.filter(row => (row.agentId ?? row.actor) === id);
  if (matches.length !== 1 || matches[0].uri !== uri) return false;
  const view = directoryRowToView(matches[0]);
  return !view.deleting && !view.notRunning && view.availability === 'available';
}

export function contactOrg(snapshot: OrgDomainSnapshot, id: string | null) {
  const matches = snapshot.orgs?.filter(row => row.id === id);
  const org = matches?.length === 1 ? matches[0] : null;
  if (snapshot.status !== 'ready' || org?.lifecycle !== 'active' || !org.role) return null;
  if (!org.spaceId?.trim() || org.legacyActive || (org.authority && org.authority.syncState !== 'ready')) return null;
  if (snapshot.leftOrgs?.includes(org.id) || snapshot.orgs?.some(row => row.id !== org.id && row.spaceId === org.spaceId)) return null;
  const detail = snapshot.details[org.id];
  if (!detail || detail.identityIssue || detail.pendingRoster || !detail.spaces?.some(space => space.id === org.spaceId)) return null;
  if (detail.people?.filter(person => person.isMe).length !== 1) return null;
  return org;
}

export function verifiedSelf(detail: OrgDetail | undefined, owner: string | null) {
  if (!detail?.people || detail.identityIssue || detail.pendingRoster) return null;
  const matches = detail.people.filter(person => person.isMe);
  if (matches.length !== 1) return null;
  const me = matches[0];
  if (!owner || me.account !== owner || me.sync !== 'synced' || !isCanonicalUserUri(me.chatTargetId)) return null;
  const self = `user:${owner}`;
  if (isCanonicalUserUri(self) && me.chatTargetId !== self) return null;
  if (detail.people.some(person => person !== me && (person.account === me.account || person.chatTargetId === me.chatTargetId))) return null;
  const network = detail.network;
  if (!network?.panes.directory || !network.selfDeviceId?.trim()) return null;
  const current = network.devices?.filter(device => device.id === network.selfDeviceId);
  if (current?.length !== 1 || current[0].owner.replace(/^user:/, '') !== owner) return null;
  return { chatTargetId: me.chatTargetId, deviceId: network.selfDeviceId };
}
