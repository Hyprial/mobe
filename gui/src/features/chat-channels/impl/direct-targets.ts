import { isCanonicalUserUri } from '../../../lib/user-address';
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

function userAddress(identity?: string): string | undefined {
  return identity?.startsWith('u.') ? `user:${identity}` : identity;
}

export async function readDirectTargets(read: ReadChatTargets, identity?: string) {
  const [agents, users] = await Promise.all([read('agent'), read('user').catch(() => [])]);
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
  if (local.length > 1 || (localUser && isCanonicalUserUri(bound) && bound !== localUser)) return { eligible };
  for (const row of verified) {
    if (row.status === 'unknown' && row.targetUri !== bound && Array.isArray(row.orgs) && row.orgs.length > 0
      && row.orgs.every(org => typeof org === 'string' && org.trim().length > 0)) eligible.push(row);
  }
  return { eligible, localUser };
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

function messageOf(entry: HistoryPage['entries'][number], targetId: string, reader: Reader): ConversationMessage {
  const sender = typeof entry.author === 'string' && entry.author.length > 0 ? entry.author : entry.from;
  const system = entry.messageClass === 'system';
  return {
    id: entry.messageId, targetId, author: system ? 'system' : authorOf({ ...entry, from: sender }, targetId, reader),
    text: entry.message, createdAt: new Date(entry.createdAtMs).toISOString(),
    ...(system ? {} : { authorId: sender }), ...(entry.bodyOmitted === undefined ? {} : { bodyNotRecorded: true }),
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
