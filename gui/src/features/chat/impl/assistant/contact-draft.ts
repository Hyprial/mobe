import { isCanonicalUserUri } from '../../../../lib/user-address';
import type { ConnectedChatSnapshot, VerifiedOrgContact } from '../../../chat-channels';
import type { OrgDomainSnapshot } from '../../../org';

export type Contact = {
  readonly uri: string;
  readonly name: string;
  readonly account: string;
  readonly orgId: string;
  readonly orgName: string;
  readonly verified?: VerifiedOrgContact;
};

export function parseRecipient(input: string) {
  const heading = input.trimStart().match(/^(?:给([^：:\n\r]*)发消息|告诉([^：:\n\r]*))[：:]([\s\S]*)$/u);
  if (!heading) return null;
  const name = (heading[1] ?? heading[2]).trim();
  const text = heading[3];
  const exact = Boolean(name && text.trim()) && !/[,，、；;和与及&]|^(?:我|自己|本人|他|她|对方|大家|他们|她们)$/u.test(name);
  return { name, text, exact };
}

export function contactScope(snapshot: OrgDomainSnapshot) {
  return JSON.stringify([snapshot.currentOrgId, snapshot.status,
    snapshot.orgs?.map(row => [row.id, row.spaceId, row.lifecycle, row.name])]);
}

export function localCandidate(snapshot: OrgDomainSnapshot, orgId?: string) {
  const local = new Set<string>();
  for (const org of snapshot.orgs ?? []) {
    if (org.lifecycle !== 'active' || (orgId && orgId !== org.id)) continue;
    const detail = snapshot.details[org.id];
    if (!detail?.people || detail.identityIssue !== undefined) continue;
    const mine = detail.people.filter(row => row.isMe);
    if (mine.length !== 1 || mine[0].sync !== 'synced' || !isCanonicalUserUri(mine[0].chatTargetId)) return;
    local.add(mine[0].chatTargetId);
  }
  return local.size === 1 ? [...local][0] : undefined;
}

function conflictingAddresses(snapshot: OrgDomainSnapshot) {
  const accounts = new Map<string, string>();
  const addresses = new Map<string, string>();
  const conflicts = new Set<string>();
  for (const org of snapshot.orgs ?? []) {
    if (org.lifecycle !== 'active') continue;
    for (const { account, chatTargetId: uri } of snapshot.details[org.id]?.people ?? []) {
      if (!uri || !account) continue;
      const other = addresses.get(account);
      if (other && other !== uri) {
        conflicts.add(uri);
        conflicts.add(other);
      }
      if (accounts.has(uri) && accounts.get(uri) !== account) conflicts.add(uri);
      addresses.set(account, uri);
      accounts.set(uri, account);
    }
  }
  return conflicts;
}

export function contacts(
  snapshot: OrgDomainSnapshot, state: ConnectedChatSnapshot, input: string, localInbox: string | undefined,
  fallback?: { generation: string; orgId?: string },
) {
  const rows = new Map<string, Contact>();
  const matches = new Set<string>();
  const targets = new Map(state.targets.map(row => [row.id, row]));
  let uncertain = false;
  let invalidRow = false;
  const disputed = fallback ? conflictingAddresses(snapshot) : undefined;
  for (const org of snapshot.orgs ?? []) {
    if (org.lifecycle !== 'active' || (fallback?.orgId && org.id !== fallback.orgId)) continue;
    const detail = snapshot.details[org.id];
    const people = detail?.people;
    const mine = people?.filter(row => row.isMe);
    if (!people || mine?.length !== 1 || !isCanonicalUserUri(localInbox) || mine[0].chatTargetId !== localInbox
      || (fallback && (!fallback.generation?.trim() || !org.id.trim() || snapshot.status !== 'ready'
        || detail.identityIssue !== undefined || mine[0].sync !== 'synced' || !mine[0].account?.trim()))) {
      uncertain = true;
      continue;
    }
    const ids = new Set<string>();
    const accounts = new Set<string>();
    const repeated = new Set<string>();
    for (const { account, chatTargetId: id } of people) {
      if (accounts.has(account)) repeated.add(account);
      accounts.add(account);
      if (!id) continue;
      if (ids.has(id)) repeated.add(id);
      ids.add(id);
    }
    if (fallback && (repeated.has(localInbox) || repeated.has(mine[0].account))) {
      uncertain = true;
      continue;
    }
    for (const row of people) {
      const { displayName: name, account, chatTargetId: uri } = row;
      const hit = Boolean(input && (input === account || input === name));
      const target = uri ? targets.get(uri) : undefined;
      if (row.isMe || !isCanonicalUserUri(uri) || uri === mine[0].chatTargetId
        || (fallback ? row.sync !== 'synced' || !name?.trim() : target?.kind !== 'human' || !target.orgs?.includes(org.id))
        || !account?.trim() || disputed?.has(uri) || repeated.has(uri) || repeated.has(account)) {
        if (hit) uncertain = true;
        if (!row.isMe) invalidRow = true;
        continue;
      }
      if (hit) matches.add(uri);
      const previous = rows.get(uri);
      if (!previous || hit) rows.set(uri, {
        uri, account, name, orgId: org.id, orgName: org.name,
        ...(fallback ? { verified: { orgId: org.id, uri, account, displayName: name, loginGeneration: fallback.generation } } : {}),
      });
    }
  }
  const [first] = matches;
  const exact = matches.size === 1 && !uncertain ? rows.get(first) : undefined;
  const label = (row: Contact) => row.account + ' · ' + row.orgName;
  const labels = new Set<string>();
  const duplicates = new Set<string>();
  for (const row of rows.values()) {
    if (labels.has(label(row))) duplicates.add(label(row));
    labels.add(label(row));
  }
  const choices = [...rows.values()].map(row => ({
    ...row, subtitle: duplicates.has(label(row)) ? label(row) + ' · ' + row.orgId : label(row),
  }));
  return { choices, exact, unverified: Boolean(fallback && !choices.length && (uncertain || invalidRow)) };
}

export function sameContact(a: Contact | undefined, b: Contact) {
  return a?.uri === b.uri && a.account === b.account && a.name === b.name && a.orgId === b.orgId && a.orgName === b.orgName
    && a.verified?.loginGeneration === b.verified?.loginGeneration;
}
