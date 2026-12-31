/*
 * Decision record (GUI rework P3 layer B, 2026-12-09; P3-plan §1.3, §1.6, §4.1, §4.2):
 * - Pure: the overview page model is computed from the domain snapshot, the viewed organisation and the requested
 *   tab. A tab whose data the daemon did not give is absent, not greyed. Topology is never offered (owner #19).
 * - Stat cards say "—" with 状态未确认 when their source is null; a sub-organisation's devices belong to its root
 *   (phase-one), so its machine card and machines tab point at the root instead of counting.
 * - Sub-organisations are the joined ones only (`org.list` rows whose parent is this organisation, owner #18). The
 *   lead is known only when it is me; otherwise it is 负责人未确认.
 * - The files tab is a list (owner #23): one row per space and per top-level folder, with its document count.
 *   A file read the catalog refuses removes the tab; a dispatched read that failed keeps the tab with its failure
 *   text and 刷新, because an empty list there would claim the space is empty.
 * - Invitations: an owner gets the generate entry when the method is offered; anyone else reads that only owners
 *   can invite (§1.6). The pending/accepted lists wait for the daemon (owner #20) and are not drawn.
 * - A person's chat target comes only from the verified roster UID. An unverified seat can retry the roster read.
 * - A failed list re-read keeps the old rows (§1). When those rows lack the viewed organisation, the page is the read
 *   failure with 重新读取, not 未加入组织: a create whose follow-up list read failed must not look like nothing.
 */
import { MACHINE_STATUS_LABELS, ORG_COPY } from '../domain/copy';
import { childOrgs } from '../domain/selectors';
import { membershipRevoked } from '../domain/roster/access';
import type {
  OrgAgentRecord,
  OrgDetail,
  OrgDomainSnapshot,
  OrgPerson,
  OrgSummary,
} from '../domain/types';
import type { OrgTab } from '../../../../state/routes';

export type OrgOverviewStatus = 'loading' | 'error' | 'empty' | 'missing' | 'ready' | 'revoked';

export interface OverviewOrg {
  readonly id: string;
  readonly name: string;
  readonly spaceId: string | null;
  readonly owner: boolean;
}

export interface StatCard {
  readonly key: 'members' | 'agents' | 'machines' | 'sub-orgs';
  readonly value: string;
  readonly label: string;
  readonly note: string | null;
}

export interface PersonRow {
  readonly id: string;
  readonly spaceId?: string;
  readonly owner: string;
  readonly name: string;
  readonly subtitle: string;
  readonly isMe: boolean;
  readonly target: string | null | undefined;
  readonly chatPending?: boolean;
}

export interface AgentRow {
  readonly id: string;
  readonly name: string;
  readonly subtitle: string;
  readonly target: string | null;
}

export interface SubOrgRow {
  readonly id: string;
  readonly name: string;
  readonly subtitle: string;
}

export interface MachineRow {
  readonly id: string;
  readonly name: string;
  readonly subtitle: string;
}

export type MachinesModel =
  | { readonly kind: 'list'; readonly rows: readonly MachineRow[] }
  | { readonly kind: 'root'; readonly rootId: string; readonly rootName: string };

export interface SpaceRow {
  readonly path: string;
  readonly count: string;
}

export type InviteModel = 'owner' | 'owner-only';

export interface OrgOverviewModel {
  readonly status: OrgOverviewStatus;
  readonly error: string | null;
  readonly org: OverviewOrg | null;
  readonly tabs: readonly OrgTab[];
  readonly tab: OrgTab;
  readonly stats: readonly StatCard[];
  readonly people: readonly PersonRow[] | null;
  readonly networkOrgIds: readonly string[] | null;
  readonly networkUnavailableOrgs: readonly { readonly org: string; readonly reason: string }[];
  readonly membersReadStatus: 'loading' | 'ready' | 'error' | null;
  readonly agents: readonly AgentRow[] | null;
  readonly subOrgs: readonly SubOrgRow[];
  readonly machines: MachinesModel | null;
  readonly spaces: readonly SpaceRow[] | null;
  readonly filesFailed: boolean;
  readonly invite: InviteModel | null;
}

export const ORG_TAB_LABELS: Readonly<Record<OrgTab, string>> = {
  overview: '概览',
  members: '成员',
  'sub-orgs': '子组织',
  machines: '机器',
  topology: '拓扑',
  files: '文件',
  invites: '邀请',
};

export interface OrgOverviewInput {
  readonly snapshot: OrgDomainSnapshot;
  readonly viewedId: string | null;
  readonly requestedTab: OrgTab | undefined;
  readonly detailError: string | null;
  readonly inviteOffered: boolean;
  readonly membersRefused?: boolean;
  readonly filesRefused?: boolean;
  readonly membersReadStatus?: 'loading' | 'ready' | 'error';
}

export function ancestry(orgs: readonly OrgSummary[], org: OrgSummary): readonly OrgSummary[] {
  const byId = new Map(orgs.map((row) => [row.id, row]));
  const chain: OrgSummary[] = [org];
  const seen = new Set([org.id]);
  let parent = org.parentId === null ? undefined : byId.get(org.parentId);
  while (parent && !seen.has(parent.id)) {
    chain.unshift(parent);
    seen.add(parent.id);
    parent = parent.parentId === null ? undefined : byId.get(parent.parentId);
  }
  return chain;
}

function card(key: StatCard['key'], count: number | null, label: string, note?: string): StatCard {
  return {
    key,
    value: count === null ? '—' : String(count),
    label,
    note: note ?? (count === null ? ORG_COPY.unknown : null),
  };
}

export function personRow(person: OrgPerson): PersonRow {
  return {
    id: person.id,
    spaceId: person.spaceId,
    owner: person.account,
    name: person.displayName,
    subtitle: person.role === 'owner' ? '所有者' : '成员',
    isMe: person.isMe,
    target: person.isMe ? null : person.chatTargetId,
  };
}

export function subOrgLead(child: OrgSummary): string {
  return child.role === 'owner' ? '负责人 我' : '负责人未确认';
}

export function subOrgRows(snapshot: OrgDomainSnapshot, children: readonly OrgSummary[]): readonly SubOrgRow[] {
  return children.map((child) => {
    const names = (snapshot.orgAgentDirectory?.[child.id] ?? []).map((agent) => agent.name);
    return { id: child.id, name: child.name, subtitle: [subOrgLead(child), ...names].join(' · ') };
  });
}

function knownMachine(label: string): boolean {
  return label !== '' && label !== ORG_COPY.unknown;
}

function agentRow(agent: OrgAgentRecord): AgentRow {
  return {
    id: agent.id,
    name: agent.name,
    subtitle: knownMachine(agent.machineLabel) ? `Agent · ${agent.machineLabel}` : 'Agent',
    target: agent.chatTargetId ?? null,
  };
}

function ownerShort(owner: string): string {
  return owner.startsWith('user:') ? owner.slice('user:'.length) : owner;
}

function machineRows(detail: OrgDetail, agents: readonly OrgAgentRecord[] | null): readonly MachineRow[] | null {
  if (detail.machines === null) return null;
  return detail.machines.map((machine) => {
    const count = agents?.filter((agent) => agent.machineLabel === machine.id).length ?? 0;
    const owner = ownerShort(machine.ownerLabel);
    const parts = [MACHINE_STATUS_LABELS[machine.status], ...(count > 0 ? [`${count} 个 Agent`] : [])];
    return {
      id: machine.id,
      name: owner ? `${machine.hostname}（${owner}）` : machine.hostname,
      subtitle: parts.join(' · '),
    };
  });
}

function spaceRows(detail: OrgDetail, orgName: string): readonly SpaceRow[] | null {
  if (detail.spaces === null || detail.filesStatus === 'error') return null;
  const rows: SpaceRow[] = [];
  for (const space of detail.spaces) {
    const entries = (detail.files[space.id] ?? []).map((entry) => ({ ...entry, path: entry.path.replace(/^\/+/, '') }));
    const documents = entries.filter((entry) => entry.kind === 'file');
    rows.push({ path: `/${orgName}`, count: `${documents.length} 份文档` });
    for (const folder of entries.filter((entry) => entry.kind === 'folder' && !entry.path.includes('/'))) {
      const inside = documents.filter((entry) => entry.path.startsWith(`${folder.path}/`)).length;
      rows.push({ path: `/${orgName}/${folder.path}`, count: `${inside} 份文档` });
    }
  }
  return rows;
}

function emptyModel(status: OrgOverviewStatus, error: string | null, org: OverviewOrg | null): OrgOverviewModel {
  return {
    status,
    error,
    org,
    tabs: [],
    tab: 'overview',
    stats: [],
    people: null,
    networkOrgIds: null,
    networkUnavailableOrgs: [],
    membersReadStatus: null,
    agents: null,
    subOrgs: [],
    machines: null,
    spaces: null,
    filesFailed: false,
    invite: null,
  };
}

export function orgOverviewModel(input: OrgOverviewInput): OrgOverviewModel {
  const { snapshot, viewedId } = input;
  const orgs = snapshot.orgs;
  const listError = snapshot.status === 'error' ? snapshot.readError ?? ORG_COPY.unknown : null;
  if (orgs === null) return listError === null ? emptyModel('loading', null, null) : emptyModel('error', listError, null);
  const summary = viewedId === null ? undefined : orgs.find((row) => row.id === viewedId);
  if (!summary && listError !== null) return emptyModel('error', listError, null);
  if (orgs.length === 0 || viewedId === null) return emptyModel('empty', null, null);
  if (!summary) return emptyModel('missing', null, null);
  const detail = snapshot.details[summary.id];
  if (membershipRevoked(detail)) return { ...emptyModel('revoked', null, null), tab: 'members', tabs: ['members'] };
  const org: OverviewOrg = {
    id: summary.id,
    name: summary.name,
    spaceId: summary.spaceId ?? null,
    owner: summary.role === 'owner',
  };
  if (detail === undefined) {
    const error = listError ?? input.detailError;
    return error === null ? emptyModel('loading', null, org) : emptyModel('error', error, org);
  }

  const directory = snapshot.orgAgentDirectory?.[summary.id] ?? null;
  const rosterIssue = input.detailError ?? detail.identityIssue;
  const people = detail.people ?? detail.presentationRoster ?? detail.previousRoster ?? null;
  console.error('DEBUG_MODEL', summary.id, people?.map(person => person.account), detail.identityIssue, detail.presentationRoster?.length);
  const children = childOrgs(orgs, summary.id);
  const root = ancestry(orgs, summary)[0]!;
  const isSub = summary.parentId !== null && root.id !== summary.id;
  const machines: MachinesModel | null = isSub
    ? { kind: 'root', rootId: root.id, rootName: root.name }
    : (() => {
        const rows = machineRows(detail, directory);
        return rows === null ? null : { kind: 'list', rows };
      })();
  const online = detail.machines?.filter((machine) => machine.status === 'online').length ?? null;
  const running = directory === null || directory.some((agent) => agent.runState === 'unknown')
    ? null
    : directory.filter((agent) => agent.runState === 'running').length;
  const stats: StatCard[] = [
    card('members', people?.length ?? null, '成员'),
    card('agents', directory?.length ?? null, running === null ? 'Agent' : `Agent · ${running} 运行中`),
    isSub
      ? card('machines', null, '机器在线', `设备在根组织 ${root.name} 管理`)
      : card('machines', online, '机器在线'),
    card('sub-orgs', children.length, '子组织'),
  ];
  const filesRefused = input.filesRefused === true;
  const spaces = filesRefused ? null : spaceRows(detail, summary.name);
  const filesFailed = !filesRefused && detail.spaces !== null && detail.filesStatus === 'error';
  const invite: InviteModel | null = org.owner ? (input.inviteOffered && !rosterIssue && !listError ? 'owner' : null) : 'owner-only';
  const tabs: OrgTab[] = ['overview'];
  if (!input.membersRefused && (people !== null || rosterIssue)) tabs.push('members');
  tabs.push('sub-orgs');
  if (machines !== null) tabs.push('machines');
  if (spaces !== null || filesFailed) tabs.push('files');
  if (invite !== null || (org.owner && input.inviteOffered)) tabs.push('invites');
  const tab = input.requestedTab !== undefined && tabs.includes(input.requestedTab) ? input.requestedTab : 'overview';
  return {
    status: 'ready',
    error: listError,
    org,
    tabs,
    tab,
    stats,
    people: people?.map(person => ({
      ...personRow(person),
      ...(rosterIssue && !person.isMe ? { target: undefined } : {}),
      chatPending: snapshot.status === 'loading',
    })) ?? null,
    networkOrgIds: detail.network?.orgIds ?? null,
    networkUnavailableOrgs: detail.network?.unavailableOrgs ?? [],
    membersReadStatus: input.membersReadStatus ?? detail.membersStatus ?? 'error',
    agents: directory?.map(agentRow) ?? null,
    subOrgs: subOrgRows(snapshot, children),
    machines,
    spaces,
    filesFailed,
    invite,
  };
}
