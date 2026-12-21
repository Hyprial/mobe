/*
 * Decision record (GUI rework P3 layer A, 2026-12-09; P3-plan §1.2, §1.7, §2.2):
 * - The organisation being viewed is the shell's GUI-local `currentOrgId`, resolved through
 *   `resolveViewedOrgId`; every model here takes that resolved id and never writes the daemon.
 * - Selecting the daemon's current organisation writes null, which means "the daemon's current organisation".
 * - A pill, a switcher row or an account line is drawn only from a read list; unwired, loading and failed reads
 *   without a list draw nothing rather than an empty organisation. A failed re-read over an empty list is the
 *   re-read button, not join-or-create.
 * - A role the source did not give reads 「角色未确认」, never member or owner.
 * - A group conversation does not belong to an organisation (GLOSSARY), so it has no object pill.
 * - A person's pill comes from the loaded `detail.people` of each listed organisation; an agent's from the agent
 *   directory. An agent whose directory lists no organisation still listed here is offered join or create.
 */
import { membershipNotice } from '../domain/membership';
import { orgTree, resolveViewedOrgId, sameUser } from '../domain/selectors';
import type { OrgDomainSnapshot, OrgSummary } from '../domain/types';
import type { ObjectPanelSubject } from '../../../../state/routes';

export interface OrgBadge {
  readonly id: string;
  readonly name: string;
}

export interface OrgPillModel {
  readonly status: 'unwired' | 'loading' | 'error' | 'none' | 'ready';
  readonly current: OrgBadge | null;
}

export interface OrgSwitcherRow {
  readonly id: string;
  readonly name: string;
  readonly depth: number;
  readonly roleLabel: string;
  readonly current: boolean;
  readonly manageable: boolean;
}

export type ObjectOrgPillModel =
  | { readonly kind: 'org'; readonly orgId: string; readonly name: string; readonly more: number }
  | { readonly kind: 'join' };

const ROLE_UNKNOWN = '角色未确认';

function roleName(org: OrgSummary): string {
  if (org.role === 'owner') return '所有者';
  if (org.role === 'member') return '成员';
  return ROLE_UNKNOWN;
}

function badge(org: OrgSummary): OrgBadge {
  return { id: org.id, name: org.name };
}

function viewedOrg(snapshot: OrgDomainSnapshot, viewedId: string | null): OrgSummary | null {
  const orgs = snapshot.orgs ?? [];
  const id = resolveViewedOrgId(viewedId, snapshot);
  return orgs.find((org) => org.id === id) ?? null;
}

export function orgPillModel(snapshot: OrgDomainSnapshot, viewedId: string | null): OrgPillModel {
  if (snapshot.status === 'unwired') return { status: 'unwired', current: null };
  if (snapshot.orgs === null) {
    return { status: snapshot.status === 'error' ? 'error' : 'loading', current: null };
  }
  if (snapshot.orgs.length === 0) return { status: snapshot.status === 'error' ? 'error' : 'none', current: null };
  const org = viewedOrg(snapshot, viewedId);
  return { status: 'ready', current: org === null ? null : badge(org) };
}

export function orgSwitcherRows(snapshot: OrgDomainSnapshot, viewedId: string | null): readonly OrgSwitcherRow[] {
  if (snapshot.status === 'unwired' || snapshot.orgs === null) return [];
  const current = resolveViewedOrgId(viewedId, snapshot);
  return orgTree(snapshot.orgs).map(({ org, depth }) => ({
    id: org.id,
    name: org.name,
    depth,
    roleLabel: membershipNotice(org) ?? (org.role === null ? ROLE_UNKNOWN : `${roleName(org)} · OrgFS 空间`),
    current: org.id === current,
    manageable: org.role === 'owner' && !membershipNotice(org),
  }));
}

/** The value the switcher writes to the shell: null when the row is the daemon's current organisation. */
export function selectionFor(orgId: string, snapshot: OrgDomainSnapshot): string | null {
  return orgId === snapshot.currentOrgId ? null : orgId;
}

export function accountOrgLine(snapshot: OrgDomainSnapshot, viewedId: string | null): string | null {
  if (snapshot.status === 'unwired' || snapshot.orgs === null) return null;
  if (snapshot.status === 'error') return '组织读取失败';
  if (snapshot.orgs.length === 0) return '还没有组织';
  const org = viewedOrg(snapshot, viewedId);
  return org === null ? null : `${roleName(org)} · ${org.name}`;
}

function pickViewedFirst(
  matches: readonly OrgSummary[],
  snapshot: OrgDomainSnapshot,
  viewedId: string | null,
): ObjectOrgPillModel | null {
  if (matches.length === 0) return null;
  const current = resolveViewedOrgId(viewedId, snapshot);
  const first = matches.find((org) => org.id === current) ?? matches[0];
  return { kind: 'org', orgId: first.id, name: first.name, more: matches.length - 1 };
}

export function objectOrgPillModel(
  subject: ObjectPanelSubject,
  snapshot: OrgDomainSnapshot,
  viewedId: string | null,
): ObjectOrgPillModel | null {
  if (subject.kind === 'group' || snapshot.status === 'unwired' || snapshot.orgs === null) return null;
  const orgs = snapshot.orgs;
  if (subject.kind === 'person') {
    const shared = orgs.filter((org) =>
      (snapshot.details[org.id]?.people ?? []).some((person) => sameUser(person.id, subject.userId)),
    );
    return pickViewedFirst(shared, snapshot, viewedId);
  }
  const listed = snapshot.agentOrgs?.[subject.agentId];
  if (listed === undefined) return null;
  const member = orgs.filter((org) => listed.includes(org.id));
  return pickViewedFirst(member, snapshot, viewedId) ?? { kind: 'join' };
}
