/**
 * Decision record (#1487, 2026-12-20, t1rd ruling): the directory read also records every address it listed and
 * whether the person read answered, so a conversation the connection cannot address stays listed read-only and
 * `directReadonlyReason` says truthfully why: an agent or person no longer listed, one listed but not deliverable,
 * or a connection that cannot read people at all (the phone, whose `targets` admits agents only).
 * Decision update (#1487, 2026-12-24, t1rd ruling): the listing keeps the name of every listed row, so a listed agent
 * that cannot receive now still shows its name. `directNames` never uses an address as a title: without a name a
 * person is 「联系人」 and an agent 「未知 Agent」, since no read proves that an agent was removed. Several unnamed
 * conversations of one kind add the last four characters of the address.
 */
import { isCanonicalUserUri, readableName, userAddress } from '../../../lib/user-address';
import { historyBlockMetadata, type HistoryPage } from './message-read-api';
import type { SessionTarget, ConversationMessage } from '../../../state/gui-view-model';
import { agentTargetDisplayName } from '../../agent-chat';
import { isCanonicalAgentUri } from './daemon-api';
import type { SendDirectoryTarget } from './send-session-selection';

export interface ConnectedChatTargetRow extends SendDirectoryTarget {
  readonly actor: string | null;
  readonly agentId?: string | null;
  readonly displayName?: string | null;
  readonly status?: string;
  readonly orgs?: readonly string[];
}

export type ReadChatTargets = (kind: 'agent' | 'user') => Promise<readonly ConnectedChatTargetRow[]>;

export interface DirectoryListing {
  readonly agents: readonly string[];
  readonly users: readonly string[] | null;
  readonly names: ReadonlyMap<string, string>;
}

export interface DirectName {
  readonly title: string;
  readonly named: boolean;
}

/** Titles for direct peers: the directory's name, then `known`, then a label that never contains the whole address. */
export function directNames(
  peers: readonly string[],
  targets: readonly SessionTarget[],
  listing: DirectoryListing | undefined,
  known?: ReadonlyMap<string, string>,
): ReadonlyMap<string, DirectName> {
  const listed = new Map(targets.map(row => [row.id, row.displayName]));
  const nameOf = (peer: string) => [listed.get(peer), listing?.names.get(peer), known?.get(peer)]
    .find(name => readableName(name) && name !== peer);
  const label = (peer: string) => peer.startsWith('user:') ? '联系人' : '未知 Agent';
  const unique = [...new Set(peers)];
  const unnamed = unique.filter(peer => !nameOf(peer)).map(label);
  return new Map(unique.map((peer): [string, DirectName] => {
    const name = nameOf(peer);
    if (name) return [peer, { title: name, named: true }];
    const alone = unnamed.filter(row => row === label(peer)).length === 1;
    return [peer, { title: alone ? label(peer) : `${label(peer)} · ${peer.slice(-4)}`, named: false }];
  }));
}

/** Why a direct conversation with `peer` cannot be written to, or null when the directory has it as a target. */
export function directReadonlyReason(
  peer: string,
  targets: readonly SessionTarget[],
  listing: DirectoryListing | undefined,
  phone: boolean,
): string | null {
  if (!listing) return null;
  if (peer.startsWith('user:')) {
    if (listing.users === null) return phone ? '不能从手机给联系人发消息，只能查看。' : '当前连接读不到联系人目录，只能查看。';
    if (!listing.users.includes(peer)) return '这位联系人已不在目录中，只能查看。';
    return targets.some(row => row.id === peer) ? null : '这位联系人现在不能接收消息，只能查看。';
  }
  if (!listing.agents.includes(peer)) return '这个 Agent 已不在目录中，只能查看。';
  return targets.some(row => row.id === peer) ? null : '这个 Agent 现在不能接收消息，只能查看。';
}

export async function readDirectTargets(read: ReadChatTargets, identity?: string) {
  const [agents, userRead] = await Promise.all([read('agent'), read('user').catch(() => null)]);
  const users = userRead ?? [];
  const listing: DirectoryListing = {
    agents: agents.map(row => row.targetUri), users: userRead ? userRead.map(row => row.targetUri) : null,
    names: new Map([...agents, ...users].map(row => [row.targetUri, agentTargetDisplayName(row)])),
  };
  const eligible = agents.filter(row => row.targetKind === 'agent' && row.deliverable && isCanonicalAgentUri(row.targetUri));
  const bound = userAddress(identity);
  const seen = new Set<string>();
  const duplicates = new Set<string>();
  for (const row of users) {
    if (seen.has(row.targetUri)) duplicates.add(row.targetUri);
    seen.add(row.targetUri);
  }
  const verified = users.filter(row => row.targetKind === 'user' && row.deliverable === true
    && isCanonicalUserUri(row.targetUri) && row.actor === row.targetUri && !duplicates.has(row.targetUri));
  const local = verified.filter(row => row.status === 'local-inbox');
  const localUser = local[0]?.targetUri;
  if (local.length > 1 || (localUser && isCanonicalUserUri(bound) && bound !== localUser)) return { eligible, listing };
  for (const row of verified) {
    if (row.status === 'unknown' && row.targetUri !== bound && Array.isArray(row.orgs) && row.orgs.length > 0
      && row.orgs.every(org => typeof org === 'string' && org.trim().length > 0)) eligible.push(row);
  }
  return { eligible, localUser, listing };
}

export function targetOf(row: ConnectedChatTargetRow): SessionTarget {
  const person = row.targetKind === 'user';
  return {
    id: row.targetUri,
    ...(person ? { orgs: row.orgs } : { agentId: row.agentId }),
    kind: person ? 'human' : 'agent',
    displayName: agentTargetDisplayName(row),
    role: person ? '成员' : row.targetUri,
    availability: row.status === 'online' ? 'available' : 'needs-connection',
    avatarTone: person ? 'lilac' : 'green',
    capabilities: [],
  };
}

export type Reader = { identity?: string; participant?: string; localUser?: string };

function authorOf(
  { from, to }: HistoryPage['entries'][number], peer: string, reader: Reader,
): ConversationMessage['author'] {
  if (peer.startsWith('user:')) {
    const sender = userAddress(from);
    return sender !== peer && (sender === reader.localUser || sender === userAddress(reader.identity)
      || sender === userAddress(reader.participant)) ? 'user' : 'assistant';
  }
  const identity = reader.identity?.startsWith('u.') ? reader.participant ?? reader.identity : reader.identity;
  if (!identity) return from.startsWith('user:') ? 'user' : 'assistant';
  if (from === identity) return 'user';
  const ownerAlias = identity.startsWith('user:') && !identity.startsWith('user:u.');
  return ownerAlias && from.startsWith('user:u.') && to === peer ? 'user' : 'assistant';
}

function samePrincipal(left: string, right: string): boolean {
  return left === right || userAddress(left) === userAddress(right);
}

function localPrincipal(value: string, reader: Reader): boolean {
  return [reader.identity, reader.participant, reader.localUser]
    .filter((candidate): candidate is string => typeof candidate === 'string')
    .some(candidate => samePrincipal(value, candidate));
}

function replyReferenceOf(
  entry: HistoryPage['entries'][number], targetId: string, reader: Reader,
): ConversationMessage['replyTo'] | undefined {
  const reference = entry.replyTo;
  if (entry.intent !== 'reply' || !reference || !samePrincipal(reference.from, entry.to)
    || !samePrincipal(entry.from, targetId) || !localPrincipal(entry.to, reader)) return undefined;
  return {
    messageId: reference.messageId,
    authorName: localPrincipal(reference.from, reader) ? '我' : '对方',
    excerpt: reference.excerpt,
  };
}

function messageOf(entry: HistoryPage['entries'][number], targetId: string, reader: Reader): ConversationMessage {
  const sender = typeof entry.author === 'string' && entry.author.length > 0 ? entry.author : entry.from;
  const system = entry.messageClass === 'system';
  const replyTo = system ? undefined : replyReferenceOf(entry, targetId, reader);
  return {
    id: entry.messageId, targetId, author: system ? 'system' : authorOf({ ...entry, from: sender }, targetId, reader),
    text: entry.message, createdAt: new Date(entry.createdAtMs).toISOString(),
    ...(system ? {} : { authorId: sender }), ...(entry.bodyOmitted === undefined ? {} : { bodyNotRecorded: true }),
    ...(replyTo === undefined ? {} : { replyTo }),
    ...(entry.deliveryReceipt && entry.to === targetId && isCanonicalUserUri(targetId)
      && entry.from === sender && entry.kind === 'message' && !system && !entry.bodyOmitted
      && entry.editedAtMs === undefined
      ? { deliveryReceipt: entry.deliveryReceipt } : {}),
    ...historyBlockMetadata(entry),
  };
}

export function mergeMessages(current: readonly ConversationMessage[], entries: HistoryPage['entries'], targetId: string, reader: Reader): ConversationMessage[] {
  const messages = new Map(current.map(message => [message.id, message]));
  for (const item of entries) messages.set(item.messageId, messageOf(item, targetId, reader));
  return [...messages.values()].sort((a, b) => (a.createdAt ?? '').localeCompare(b.createdAt ?? '') || a.id.localeCompare(b.id));
}
