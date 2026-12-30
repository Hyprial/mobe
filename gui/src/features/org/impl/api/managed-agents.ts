import { accessRefusal, type MethodAccess } from '../../../../client';
import type { AgentOrgListResult } from '../../../../client/generated/types';
import { sameUser } from '../domain/selectors';
import type { OrgBackendClient } from './backend';
import { createOrgRequestApi } from './org-request-api';

export interface DirectoryTarget {
  readonly id: string;
  readonly spaceId: string;
  readonly owner: string;
}

interface Candidate {
  readonly agentId: string;
  readonly uri: string;
  readonly name: string;
  readonly machine: string;
  readonly selectionRevision: string;
  readonly actor: string;
}

type Change = 'added' | 'already-listed' | 'changed' | 'unknown-listed' | 'unknown';

export interface ManagedAgents {
  verifyCreated(target: DirectoryTarget, agentId: string, uri?: string): Promise<boolean>;
  candidates(target: DirectoryTarget, signal: AbortSignal): Promise<Candidate[]>;
  include(target: DirectoryTarget, selected: Candidate, signal: AbortSignal): Promise<Change>;
}

function preference(result: AgentOrgListResult, agent: Candidate, target: DirectoryTarget, label: string) {
  const rows = result.orgs.filter(row => row.spaceId === target.spaceId);
  if (result.agentId !== agent.agentId || rows.length !== 1 || rows[0].org !== label || typeof rows[0].listed !== 'boolean') {
    throw new Error('Agent directory does not match the selection');
  }
  return rows[0].listed;
}

export function createManagedAgents(client: OrgBackendClient, access?: MethodAccess): ManagedAgents | undefined {
  const agents = client.agent?.list;
  const listing = client.agent?.org;
  if (!agents || !listing || ['org.list', 'org.network', 'agent.list', 'agent.org.list', 'agent.org.add']
    .some(method => accessRefusal(access, method))) return undefined;

  const api = createOrgRequestApi(client);
  const registrations = async (target: DirectoryTarget, signal: AbortSignal) => {
    signal.throwIfAborted();
    const orgs = await api.listOrgs(signal, { includeSelectionRevision: true });
    signal.throwIfAborted();
    const { selectionRevision } = orgs;
    if (typeof selectionRevision !== 'string' || !selectionRevision.trim()) {
      throw new Error('Cannot confirm the original organization selection');
    }
    const rows = orgs.orgs.filter(row => row.org === target.id || row.spaceId === target.spaceId);
    const org = rows[0];
    if (!orgs.ok || rows.length !== 1 || org.org !== target.id || org.spaceId !== target.spaceId
      || org.role !== 'owner' || org.state !== 'active' || accessRefusal(access, 'org.network', { org: target.id })) {
      throw new Error('Cannot confirm the original organization and role');
    }
    const network = await api.network(target.id, signal);
    signal.throwIfAborted();
    const self = network.self;
    if (!network.orgs?.includes(target.id) || network.unavailableOrgs?.some(row => row.org === target.id)
      || !self?.deviceId || !sameUser(self.owner, target.owner)) {
      throw new Error('Cannot confirm the organization, account or device');
    }
    const local = await agents({}, { signal });
    signal.throwIfAborted();
    if (!local.ok) throw new Error('Cannot read local agents');
    const candidates: Candidate[] = [];
    const seen = new Set<string>();
    for (const agent of local.agents) {
      if (!sameUser(agent.owner, target.owner) || agent.machine !== self.deviceId || agent.status === 'deleting') continue;
      const { agentId, uri, actor, machine } = agent;
      if (!agentId || !actor || uri !== `agent:${target.owner.replace(/^user:/, '')}:${machine}:${agentId}` || seen.has(agentId)) {
        throw new Error('Cannot identify the local Agent');
      }
      seen.add(agentId);
      candidates.push({ agentId, uri, machine, actor, selectionRevision, name: agent.displayName || actor });
    }
    return { candidates, label: org.name || org.org };
  };

  const listed = async (target: DirectoryTarget, agent: Candidate, label: string, signal: AbortSignal) =>
    preference(await listing.list({ name: agent.uri }, { signal }), agent, target, label);

  return {
    async verifyCreated(target, agentId, uri) {
      if (!agentId || !uri) return false;
      const { signal } = new AbortController();
      try {
        const { candidates, label } = await registrations(target, signal);
        const created = candidates.find(agent => agent.agentId === agentId && agent.uri === uri);
        return created !== undefined && await listed(target, created, label, signal);
      } catch {
        return false;
      }
    },
    async candidates(target, signal) {
      const { candidates, label } = await registrations(target, signal);
      const choices: Candidate[] = [];
      for (const agent of candidates) {
        signal.throwIfAborted();
        if (!await listed(target, agent, label, signal)) choices.push(agent);
      }
      return choices;
    },
    async include(target, selected, signal) {
      let label: string;
      try {
        const current = await registrations(target, signal);
        label = current.label;
        const match = current.candidates.find(row => row.agentId === selected.agentId);
        if (!match || match.uri !== selected.uri || match.machine !== selected.machine || match.actor !== selected.actor
          || match.selectionRevision !== selected.selectionRevision) {
          return 'changed';
        }
        if (await listed(target, selected, label, signal)) return 'already-listed';
      } catch {
        return 'changed';
      }
      if (signal.aborted) return 'changed';
      const { agentId, uri, selectionRevision } = selected;
      const { spaceId } = target;
      let confirmed = false;
      try {
        const result = await listing.add({
          name: uri, org: spaceId, management: { orgId: target.id, agentId, selectionRevision },
        });
        confirmed = result.agentId === agentId && result.spaceId === spaceId && result.org === label && result.listed === true;
      } catch {
        confirmed = false;
      }
      try {
        const present = await listed(target, selected, label, new AbortController().signal);
        if (present) return confirmed ? 'added' : 'unknown-listed';
      } catch {
        return 'unknown';
      }
      return 'unknown';
    },
  };
}
