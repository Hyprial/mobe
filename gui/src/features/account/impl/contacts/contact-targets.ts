import { isCanonicalUserUri, readableName } from '../../../../lib/user-address';
import type { ManagedAgentView } from '../../../../state/agent-selectors';
import { agentDirectoryOf, directoryRowToView, type AgentDirectoryRow, type AgentsApi } from '../../../agents';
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

type ContactAgent = ManagedAgentView & { readonly localUri?: string };

function verifiedLocalOwner(row: AgentDirectoryRow, rows: readonly AgentDirectoryRow[]) {
  if (row.deleting || !row.actor || !isCanonicalAgentUri(row.uri)) return;
  const id = row.agentId ?? row.actor;
  if (rows.filter(other => other.agentId === id || other.actor === id || other.uri === row.uri).length !== 1) return;
  const [, owner, host, key] = row.uri.split(':');
  if (owner !== row.owner.replace(/^user:/, '') || host !== row.host) return;
  if (row.actor.startsWith('agent:') ? row.actor !== row.uri : key !== row.actor && key !== row.agentId) return;
  return owner;
}

export function localAgentAccount(row: AgentDirectoryRow, rows: readonly AgentDirectoryRow[]): string | undefined {
  return readableName(verifiedLocalOwner(row, rows));
}

function localAgentView(row: AgentDirectoryRow, rows: readonly AgentDirectoryRow[]): ContactAgent {
  const owner = verifiedLocalOwner(row, rows);
  return { ...directoryRowToView(row), ownerLabel: readableName(owner) ?? '', ...(owner ? { localUri: row.uri } : {}) };
}

export function localAgentViews(rows: readonly AgentDirectoryRow[]) {
  const unique = new Map(rows.map(row => [row.agentId ?? row.actor, row]));
  return Array.from(unique.values(), row => localAgentView(row, rows));
}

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
    if (row.status && !['online', 'unknown', 'offline'].includes(row.status)) continue;
    targets.set(id(row), row);
  }
  return targets;
}

export function agentAddress(view: ContactAgent, targets: AgentTargets, orgId: string | null, account: string | null) {
  if (view.deleting || (!view.remote && !view.notRunning && view.availability !== 'available')) return null;
  if (!targets) return undefined;
  const target = targets.get(view.agentId ?? view.id);
  if (!target) return null;
  if ((target.status === 'offline') !== (!view.remote && view.notRunning === true)) return null;
  if (view.remote || target.orgs?.length) {
    if (!orgId || !target.orgs?.includes(orgId)) return null;
  }
  const [, owner, device, key] = target.targetUri.split(':');
  if (!view.remote) return account === owner && target.targetUri === view.localUri ? target.targetUri : null;
  if (owner !== view.ownerLabel.replace(/^user:/, '') || device !== view.host) return null;
  return key === view.agentId ? target.targetUri : null;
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

export function currentLocalAgent(api: AgentsApi | undefined, selected: ContactAgent) {
  const fresh = agentDirectoryOf(api)?.getSnapshot();
  if (fresh?.status !== 'ready' || fresh.error !== undefined) return null;
  const matches = fresh.rows.filter(row => (row.agentId ?? row.actor) === (selected.agentId ?? selected.id));
  if (matches.length !== 1) return null;
  const view = localAgentView(matches[0], fresh.rows);
  if (view.id !== selected.id || view.agentId !== selected.agentId || view.localUri !== selected.localUri) return null;
  return view;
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
