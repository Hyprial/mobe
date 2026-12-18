import { isCanonicalUserUri } from '../../../../lib/user-address';
import type { ConnectedChatSnapshot } from '../../../chat-channels';
import type { OrgDomainSnapshot } from '../../../org';

export type Contact = {
  readonly uri: string;
  readonly name: string;
  readonly account: string;
  readonly orgId: string;
  readonly orgName: string;
};

export function parseRecipient(input: string) {
  const heading = input.trimStart().match(/^(?:给([^：:\n\r]*)发消息|告诉([^：:\n\r]*))[：:]([\s\S]*)$/u);
  if (!heading) return null;
  const name = (heading[1] ?? heading[2]).trim();
  const text = heading[3];
  const exact = Boolean(name && text.trim()) && !/[,，、；;和与及&]|^(?:我|自己|本人|他|她|对方|大家|他们|她们)$/u.test(name);
  return { name, text, exact };
}

export function contacts(snapshot: OrgDomainSnapshot, state: ConnectedChatSnapshot, input: string, localInbox: string | undefined) {
  const rows = new Map<string, Contact>();
  const matches = new Set<string>();
  const targets = new Map(state.targets.map(row => [row.id, row]));
  let uncertain = false;
  for (const org of snapshot.orgs ?? []) {
    if (org.lifecycle !== 'active') continue;
    const people = snapshot.details[org.id]?.people;
    const mine = people?.filter(row => row.isMe);
    if (!people || mine?.length !== 1 || !isCanonicalUserUri(localInbox) || mine[0].chatTargetId !== localInbox) {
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
    for (const row of people) {
      const { displayName: name, account, chatTargetId: uri } = row;
      const hit = Boolean(input && (input === account || input === name));
      const target = uri ? targets.get(uri) : undefined;
      if (row.isMe || !isCanonicalUserUri(uri) || uri === mine[0].chatTargetId
        || target?.kind !== 'human' || !target.orgs?.includes(org.id)
        || !account || repeated.has(uri) || repeated.has(account)) {
        if (hit) uncertain = true;
        continue;
      }
      if (hit) matches.add(uri);
      if (!rows.has(uri) || hit) rows.set(uri, { uri, account, name, orgId: org.id, orgName: org.name });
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
  return { choices, exact };
}

export function sameContact(a: Contact | undefined, b: Contact) {
  return a?.uri === b.uri && a.account === b.account && a.name === b.name && a.orgId === b.orgId && a.orgName === b.orgName;
}
