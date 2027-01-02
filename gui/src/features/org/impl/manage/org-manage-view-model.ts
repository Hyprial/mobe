/*
 * Decision record (GUI rework P3 layer C, 2026-12-09; P3-plan §1.4, §4.1-2, §4.1-3, owner #16, #17, #18):
 * - Pure: the manage page model comes from the domain snapshot, the viewed organisation, the requested tab and the
 *   open sheet. Tabs are 基础信息 / 成员名册 / 子组织; the roster tab is absent when the member read is.
 * - A member's role and a sub-organisation's lead are read-only. The owner can rename through org.rename; role and
 *   lead have no method. There is no 检查并发布 / 放弃改动 and no cell version (owner #16); every other write below
 *   is an immediate action with its own preview and confirmation.
 * - Only an owner gets write controls, and only for the actions the method catalog offers; anyone else sees the
 *   same page read-only with those controls absent, not greyed.
 * - A member's sheet shows the role and devices. 移出组织 is for an owner on anyone but themself; inside a
 *   sub-organisation it frees only that seat, and the sheet says so.
 * - Sub-organisations are the joined ones (owner #18). A sub-organisation's sheet shows its name, lead and
 *   Agents; 删除子组织 needs the owner of that sub-organisation.
 */
import { MACHINE_STATUS_LABELS, ORG_COPY } from '../domain/copy';
import { rosterAuthority } from '../domain/roster/confirmation';
import { childOrgs, orgPermissions } from '../domain/selectors';
import { canDeleteSubOrg, membershipRevoked } from '../domain/roster/access';
import type { OrgDomainSnapshot, OrgMachineRecord, OrgPerson } from '../domain/types';
import type { OrgManageTab } from '../../../../state/routes';
import {
  ancestry,
  personRow,
  subOrgLead,
  subOrgRows,
  type OrgOverviewStatus,
  type OverviewOrg,
  type PersonRow,
  type SubOrgRow,
} from '../overview/org-overview-view-model';

export const ORG_MANAGE_TAB_LABELS: Readonly<Record<OrgManageTab, string>> = {
  basics: '基础信息',
  roster: '成员名册',
  agents: 'Agent',
  'sub-orgs': '子组织',
};

export type OrgManageSheet =
  | { readonly kind: 'member'; readonly personId: string }
  | { readonly kind: 'sub-org'; readonly orgId: string };

export interface MemberSheetModel {
  readonly person: PersonRow;
  readonly role: string;
  readonly devices: readonly { readonly id: string; readonly label: string }[] | null;
  readonly removable: boolean;
  readonly subSeat: boolean;
}

export interface SubOrgSheetModel {
  readonly id: string;
  readonly name: string;
  readonly lead: string;
  readonly agents: readonly string[] | null;
  readonly deletable: boolean;
}

export interface OrgManageOffers {
  readonly agents?: boolean;
  readonly invite: boolean;
  readonly rename: boolean;
  readonly remove: boolean;
  readonly createSubOrg: boolean;
  readonly deleteOrg: boolean;
}

export interface OrgManageModel {
  readonly status: OrgOverviewStatus;
  readonly error: string | null;
  readonly org: OverviewOrg | null;
  readonly ownerLabel: string;
  readonly isSub: boolean;
  readonly tabs: readonly OrgManageTab[];
  readonly tab: OrgManageTab;
  readonly roster: readonly PersonRow[] | null;
  readonly rosterIssue?: string;
  readonly subOrgs: readonly SubOrgRow[];
  readonly canInvite: boolean;
  readonly canRename: boolean;
  readonly canCreateSubOrg: boolean;
  readonly canDeleteOrg: boolean;
  readonly member: MemberSheetModel | null;
  readonly subOrg: SubOrgSheetModel | null;
}

export interface OrgManageInput {
  readonly checking?: boolean;
  readonly snapshot: OrgDomainSnapshot;
  readonly viewedId: string | null;
  readonly requestedTab: OrgManageTab | undefined;
  readonly detailError: string | null;
  readonly sheet: OrgManageSheet | null;
  readonly offers: OrgManageOffers;
}

function emptyModel(status: OrgOverviewStatus, error: string | null, org: OverviewOrg | null): OrgManageModel {
  return {
    status,
    error,
    org,
    ownerLabel: '未确认',
    isSub: false,
    tabs: [],
    tab: 'basics',
    roster: null,
    subOrgs: [],
    canInvite: false,
    canRename: false,
    canCreateSubOrg: false,
    canDeleteOrg: false,
    member: null,
    subOrg: null,
  };
}

function deviceRows(person: OrgPerson, machines: readonly OrgMachineRecord[] | null): MemberSheetModel['devices'] {
  if (machines === null) return null;
  return person.machineIds.map((id) => {
    const machine = machines.find((row) => row.id === id);
    return { id, label: machine ? `${machine.hostname} · ${MACHINE_STATUS_LABELS[machine.status]}` : id };
  });
}

export function orgManageModel(input: OrgManageInput): OrgManageModel {
  const { snapshot, viewedId, offers } = input;
  const orgs = snapshot.orgs;
  const listError = snapshot.status === 'error' ? snapshot.readError ?? ORG_COPY.unknown : null;
  if (orgs === null) return listError === null ? emptyModel('loading', null, null) : emptyModel('error', listError, null);
  const summary = viewedId === null ? undefined : orgs.find((row) => row.id === viewedId);
  if (!summary && listError !== null) return emptyModel('error', listError, null);
  if (orgs.length === 0 || viewedId === null) return emptyModel('empty', null, null);
  if (!summary) return emptyModel('missing', null, null);
  const chain = ancestry(orgs, summary);
  const owner = summary.role === 'owner';
  const detail = snapshot.details[summary.id];
  if (membershipRevoked(detail)) return emptyModel('error', detail.identityIssue ?? ORG_COPY.unknown, null);
  if (input.checking) return emptyModel('loading', null, null);
  const org: OverviewOrg = {
    id: summary.id,
    name: summary.name,
    spaceId: summary.spaceId ?? null,
    owner,
  };
  if (detail === undefined) {
    const error = listError ?? input.detailError;
    return error === null ? emptyModel('loading', null, org) : emptyModel('error', error, org);
  }

  const isSub = chain.length > 1;
  const rosterIssue = input.detailError ?? detail.identityIssue;
  const people = rosterIssue
    ? detail.seatConflict ? null : detail.presentationRoster ?? detail.previousRoster ?? null
    : detail.people;
  const rosterWritable = !rosterIssue && !listError && !!rosterAuthority(snapshot, summary.id);
  const children = childOrgs(orgs, summary.id);
  const tabs: OrgManageTab[] = ['basics'];
  if (people !== null || rosterIssue) tabs.push('roster');
  if (owner && offers.agents && summary.spaceId && summary.lifecycle === 'active' && !summary.legacyActive
    && !summary.namePending && listError === null) tabs.push('agents');
  tabs.push('sub-orgs');
  const tab = input.requestedTab !== undefined && tabs.includes(input.requestedTab) ? input.requestedTab : 'basics';

  const sheet = input.sheet;
  const person = sheet?.kind === 'member' ? people?.find((row) => row.id === sheet.personId) : undefined;
  const member: MemberSheetModel | null = person
    ? {
        person: personRow(person),
        role: person.role === 'owner' ? '所有者' : '成员',
        devices: deviceRows(person, detail.machines),
        removable: rosterWritable && offers.remove && !!rosterAuthority(snapshot, summary.id, person.id),
        subSeat: isSub,
      }
    : null;
  const child = sheet?.kind === 'sub-org' ? children.find((row) => row.id === sheet.orgId) : undefined;
  const subOrg: SubOrgSheetModel | null = child
    ? {
        id: child.id,
        name: child.name,
        lead: subOrgLead(child),
        agents: snapshot.orgAgentDirectory?.[child.id]?.map((agent) => agent.name) ?? null,
        deletable: offers.deleteOrg && canDeleteSubOrg(snapshot, child.id, child.name),
      }
    : null;

  return {
    status: 'ready',
    error: listError,
    org,
    ownerLabel: owner ? '我' : '未确认',
    isSub,
    tabs,
    tab,
    roster: people?.map(personRow) ?? null,
    rosterIssue,
    subOrgs: subOrgRows(snapshot, children),
    canInvite: rosterWritable && offers.invite,
    canRename: owner && offers.rename && !!summary.spaceId && !summary.namePending && summary.lifecycle === 'active',
    canCreateSubOrg: owner && offers.createSubOrg,
    canDeleteOrg: summary.parentId === null && orgPermissions(summary, snapshot).deleteOrg && offers.deleteOrg,
    member,
    subOrg,
  };
}
