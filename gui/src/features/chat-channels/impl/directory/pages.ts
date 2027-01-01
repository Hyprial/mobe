import type { ConversationKind, ConversationPage, GroupHead } from '../message-read-api';

export function documentKey(peer: string, conversationId: string): string {
  return JSON.stringify([peer, conversationId]);
}

function newestByKey<T>(items: readonly T[], keyOf: (item: T) => string, timeOf: (item: T) => number): Map<string, T> {
  const newest = new Map<string, T>();
  for (const item of items) {
    const key = keyOf(item);
    const known = newest.get(key);
    if (!known || timeOf(item) > timeOf(known)) newest.set(key, item);
  }
  return newest;
}

export function newestSessions(entries: ConversationPage['entries']) {
  const newest = newestByKey(entries, head => documentKey(head.peer, head.conversationId), head => head.lastMessageAtMs);
  return [...newest.values()].sort((a, b) => b.lastMessageAtMs - a.lastMessageAtMs);
}

export function mergeGroups(previous: readonly GroupHead[], confirmed: readonly GroupHead[]) {
  const groups = new Map(previous.map(group => [group.conversationId, group]));
  for (const group of confirmed) groups.set(group.conversationId, group);
  return [...groups.values()].sort((a, b) => b.lastMessageAtMs - a.lastMessageAtMs);
}

export async function readDirectoryPages(
  list: (cursor?: string, kinds?: readonly ConversationKind[]) => Promise<ConversationPage>,
  includeGroups: boolean | undefined,
  fresh: () => boolean,
) {
  const entries: ConversationPage['entries'][number][] = [];
  const groupEntries: GroupHead[] = [];
  let recordUnavailable = false;
  let participant: string | undefined;
  const cursors = new Set<string>();
  let cursor: string | undefined;
  do {
    const page = includeGroups ? await list(cursor, ['direct', 'group']) : await list(cursor);
    if (!fresh()) return null;
    participant ??= page.participant;
    entries.push(...page.entries);
    if (page.groups) groupEntries.push(...page.groups);
    if (page.recordAvailable === false) recordUnavailable = true;
    cursor = page.nextCursor ?? undefined;
    if (cursor && (cursors.has(cursor) || cursors.size >= 100)) throw new Error('会话目录分页未完成，请刷新');
    if (cursor) cursors.add(cursor);
  } while (cursor);
  const groupMap = newestByKey(groupEntries, group => group.conversationId, group => group.lastMessageAtMs);
  return {
    participant,
    sessions: newestSessions(entries),
    groups: [...groupMap.values()].sort((a, b) => b.lastMessageAtMs - a.lastMessageAtMs),
    groupsUnknown: Boolean(includeGroups) && recordUnavailable,
  };
}
