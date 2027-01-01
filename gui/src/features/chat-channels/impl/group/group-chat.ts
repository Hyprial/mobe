/**
 * Decision record (group chat read controller, slice GC5-1, 2026-11-21):
 * - Owns group selection, history reconciliation, older page loading, and
 *   member-name resolution. Selection and membership fence in-flight reads.
 * - Member names follow the 3-tier fallback (`resolveGroupMemberName`): caller
 *   identity -> per-entry name table (future B1) -> cached member list -> chat
 *   target directory (`agentId` match) -> raw `memberId`.
 * - Membership events (`system.event` + `system.memberId`) are projected into
 *   concise Chinese lines rendered inline without folding.
 * - Slice GC5-4 (2026-11-21): exposes `authorId` on non-self messages and
 *   `resolveMemberName()` on `GroupChatController` so reply pre-selection and
 *   mention chips share the same 3-tier name lookup without extra requests.
 */
import { useEffect, useMemo } from 'react';
import { ClientError, DomainError, methodRefusal } from '../../../../client';
import { readableName, unnamedPerson } from '../../../../lib/user-address';
import type { UnavailableDetail } from '../../../../components/notifications';
import type { ConversationMessage } from '../../../../state/gui-view-model';
import { historyBlockMetadata, type GroupChatReadApi, type GroupHead, type HistoryPage } from '../message-read-api';
import { applyHistoryPage, EMPTY_HISTORY_PROGRESS, HISTORY_RETRY_NOTICE, historyNeedsRetry, rememberOlderRead, TAIL_HISTORY_QUERY, type HistoryProgress, type HistoryQuery } from '../history-progress';
import { HistoryQueue, historyErrorCode as errorCodeOf, temporaryHistoryError, type HistoryRefresh } from '../history-queue';
import { refreshHistory } from '../history-read';

/**
 * Why the open group cannot be read any more. `removed` is the daemon's own word (#2132): `CONVERSATION_NOT_MEMBER`
 * with `reason: "removed"`. A group whose copy is missing here gives the other two, and says nothing about removal.
 */
export type GroupAccessLoss = 'not-member' | 'not-found' | 'removed';

function wasRemoved(error: unknown): boolean {
  if (!(error instanceof DomainError)) return false;
  const data = error.data;
  return typeof data === 'object' && data !== null && (data as { readonly reason?: unknown }).reason === 'removed';
}

export interface GroupMemberNameSource {
  readonly memberId: string;
  readonly displayName: string;
}

export interface GroupTargetNameSource {
  readonly agentId?: string | null;
  readonly displayName?: string | null;
}

export interface GroupChatPort {
  readonly read: GroupChatReadApi;
  readonly onRemoved?: (conversation: string, related: ReadonlySet<string>) => void;
  readonly refreshDirectory?: () => Promise<void>;
  readonly reportUnavailable?: (subject: string, detail: UnavailableDetail) => void;
  readonly identity?: string;
}

export interface GroupChatEntry extends HistoryProgress {
  readonly historyStatus: 'loading' | 'ready' | 'error' | 'unread';
  readonly historyError?: string;
  readonly stale?: boolean;
  readonly membershipStatus?: GroupAccessLoss;
  readonly messages: readonly ConversationMessage[];
  readonly loadingMore?: boolean;
}

export interface GroupChatSnapshot {
  readonly activeGroupId: string | null;
  readonly entries: Readonly<Record<string, GroupChatEntry>>;
}

export const EMPTY_GROUP_CHAT_SNAPSHOT: GroupChatSnapshot = {
  activeGroupId: null,
  entries: {},
};

const EMPTY_GROUP_ENTRY: GroupChatEntry = {
  historyStatus: 'loading',
  messages: [],
};

interface GroupContext {
  readonly groups: readonly GroupHead[];
  readonly targets: readonly GroupTargetNameSource[];
  readonly membersByGroup: Readonly<Record<string, readonly GroupMemberNameSource[]>>;
  readonly entryNamesByGroup: Readonly<Record<string, Readonly<Record<string, string>>>>;
}

function failureText(error: unknown): string {
  if (error instanceof ClientError) {
    const requestId = error.diagnostics.requestId;
    return requestId ? `${error.code}（请求 ${requestId}）` : error.code;
  }
  return error instanceof Error && error.message ? error.message : '读取失败';
}

/** Resolves a member id to a display label using the 3-tier fallback. */
export function resolveGroupMemberName(
  memberId: string,
  options: {
    readonly identity?: string;
    readonly members?: readonly GroupMemberNameSource[];
    readonly targets?: readonly GroupTargetNameSource[];
    readonly entryNames?: Readonly<Record<string, string>>;
  },
): string {
  if (options.identity && memberId === options.identity) return '你';
  const entryName = options.entryNames?.[memberId];
  if (typeof entryName === 'string' && readableName(entryName)) return entryName;
  const member = options.members?.find(row => row.memberId === memberId);
  if (member && readableName(member.displayName)) return member.displayName;
  const target = options.targets?.find(row => row.agentId && row.agentId === memberId);
  if (target && typeof target.displayName === 'string' && target.displayName.trim().length > 0) {
    return target.displayName;
  }
  return readableName(memberId) ?? unnamedPerson(memberId);
}

function formatMembershipEvent(
  entry: HistoryPage['entries'][number],
  groupTitle: string | undefined,
  options: Parameters<typeof resolveGroupMemberName>[1],
): string {
  const system = entry.system;
  if (!system) return entry.message;
  const actor = resolveGroupMemberName(entry.from, options);
  const member = resolveGroupMemberName(system.memberId, options);
  if (system.event === 'created') {
    return groupTitle ? `${actor}创建了群聊「${groupTitle}」` : `${actor}创建了群聊`;
  }
  if (system.event === 'member-added') return `${actor}添加了 ${member}`;
  if (system.event === 'member-removed') return `${actor}移除了 ${member}`;
  if (system.event === 'member-left') return `${member} 退出了群聊`;
  return entry.message;
}

function authorOf(from: string, identity?: string): ConversationMessage['author'] {
  if (identity) return from === identity ? 'user' : 'assistant';
  return from.startsWith('user:') ? 'user' : 'assistant';
}

function groupMessageOf(
  entry: HistoryPage['entries'][number],
  groupId: string,
  context: GroupContext,
  identity?: string,
): ConversationMessage {
  const members = context.membersByGroup[groupId];
  const entryNames = context.entryNamesByGroup[groupId];
  const groupTitle = context.groups.find(group => group.conversationId === groupId)?.title;
  const nameOptions = { identity, members, targets: context.targets, entryNames };
  const isSystem = entry.messageClass === 'system';
  if (isSystem && entry.system) {
    return {
      id: entry.messageId,
      targetId: groupId,
      author: 'system',
      text: formatMembershipEvent(entry, groupTitle, nameOptions),
      createdAt: new Date(entry.createdAtMs).toISOString(),
      membershipEvent: true,
    };
  }
  const sender = typeof entry.author === 'string' && entry.author.length > 0 ? entry.author : entry.from;
  const author = isSystem ? 'system' : authorOf(sender, identity);
  const authorId = author === 'assistant' ? sender : sender;
  const authorName = author === 'assistant' ? resolveGroupMemberName(sender, nameOptions) : undefined;
  const replyTo = entry.replyTo
    ? {
      messageId: entry.replyTo.messageId,
      authorName: resolveGroupMemberName(entry.replyTo.from, nameOptions),
      excerpt: entry.replyTo.excerpt,
    }
    : undefined;
  const mentions = entry.mentions && entry.mentions.length > 0
    ? entry.mentions.map(id => resolveGroupMemberName(id, nameOptions))
    : undefined;
  return {
    id: entry.messageId,
    targetId: groupId,
    author,
    text: entry.message,
    createdAt: new Date(entry.createdAtMs).toISOString(),
    ...(entry.bodyOmitted === undefined ? {} : { bodyNotRecorded: true }),
    ...(author === 'system' ? {} : { authorId }),
    ...(authorName === undefined ? {} : { authorName }),
    ...(replyTo === undefined ? {} : { replyTo }),
    ...(mentions === undefined ? {} : { mentions }),
    ...historyBlockMetadata(entry),
  };
}

function mergeGroupMessages(
  current: readonly ConversationMessage[],
  entries: readonly HistoryPage['entries'][number][],
  groupId: string,
  context: GroupContext,
  identity?: string,
): ConversationMessage[] {
  const messages = new Map(current.map(message => [message.id, message]));
  for (const item of entries) messages.set(item.messageId, groupMessageOf(item, groupId, context, identity));
  return [...messages.values()].sort((a, b) => (a.createdAt ?? '').localeCompare(b.createdAt ?? '') || a.id.localeCompare(b.id));
}

/** Owns read-only group chat projection; components stay controlled. */
export class GroupChatController {
  private snapshot: GroupChatSnapshot = EMPTY_GROUP_CHAT_SNAPSHOT;
  private listeners = new Set<() => void>();
  private historyEpoch = 0;
  private rechecking = false;
  private readonly reads = new HistoryQueue(kind => this.readUpdates(kind));
  private context: GroupContext = { groups: [], targets: [], membersByGroup: {}, entryNamesByGroup: {} };
  private rawEntries = new Map<string, readonly HistoryPage['entries'][number][]>();

  private readonly topicRoots = new Map<string, string>();

  constructor(private readonly port: GroupChatPort) {}

  getSnapshot = (): GroupChatSnapshot => this.snapshot;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  setContext(groups: readonly GroupHead[], targets: readonly GroupTargetNameSource[]): void {
    if (this.context.groups === groups && this.context.targets === targets) return;
    for (const group of groups) {
      if (group.groupId) this.topicRoots.set(group.conversationId, group.groupId);
    }
    this.context = { ...this.context, groups, targets };
    this.reprojectAll();
  }

  setMembers(groupId: string, members: readonly GroupMemberNameSource[]): void {
    this.context = {
      ...this.context,
      membersByGroup: { ...this.context.membersByGroup, [groupId]: members },
    };
    this.reprojectGroup(groupId);
  }

  private reprojectAll(): void {
    const nextEntries: Record<string, GroupChatEntry> = {};
    let changed = false;
    for (const [groupId, entry] of Object.entries(this.snapshot.entries)) {
      const raw = this.rawEntries.get(groupId);
      if (!raw || entry.historyStatus === 'loading') {
        nextEntries[groupId] = entry;
        continue;
      }
      changed = true;
      nextEntries[groupId] = {
        ...entry,
        messages: mergeGroupMessages([], raw, groupId, this.context, this.port.identity),
      };
    }
    if (changed) this.update({ entries: nextEntries });
  }

  private reprojectGroup(groupId: string): void {
    const entry = this.snapshot.entries[groupId];
    const raw = this.rawEntries.get(groupId);
    if (!entry || !raw || entry.historyStatus === 'loading') return;
    this.entry(groupId, {
      messages: mergeGroupMessages([], raw, groupId, this.context, this.port.identity),
    });
  }

  private update(change: Partial<GroupChatSnapshot>): void {
    this.snapshot = { ...this.snapshot, ...change };
    this.listeners.forEach(listener => listener());
  }

  private entry(groupId: string, change: Partial<GroupChatEntry>): void {
    this.update({
      entries: {
        ...this.snapshot.entries,
        [groupId]: { ...(this.snapshot.entries[groupId] ?? EMPTY_GROUP_ENTRY), ...change },
      },
    });
  }

  private storeRawEntries(groupId: string, entries: HistoryPage['entries']): void {
    const existing = new Map((this.rawEntries.get(groupId) ?? []).map(item => [item.messageId, item]));
    for (const item of entries) existing.set(item.messageId, item);
    this.rawEntries.set(groupId, [...existing.values()]);
  }

  private mergeEntryNames(
    groupId: string,
    memberNames?: Readonly<Record<string, string>>,
    replace = false,
  ): void {
    if (!replace && !memberNames) return;
    const nextNames = replace
      ? { ...(memberNames ?? {}) }
      : { ...(this.context.entryNamesByGroup[groupId] ?? {}), ...memberNames };
    this.context = {
      ...this.context,
      entryNamesByGroup: { ...this.context.entryNamesByGroup, [groupId]: nextNames },
    };
  }

  observeRecheck(groupId: string) {
    const epoch = this.historyEpoch;
    return this.reads.observeRecheck(
      () => epoch === this.historyEpoch && this.snapshot.activeGroupId === groupId,
      error => { if (this.rejectMembership(groupId, error)) void this.recheckAccess(); },
    );
  }

  private rejectMembership(groupId: string, error: unknown): boolean {
    const code = errorCodeOf(error);
    const membership = code === 'CONVERSATION_NOT_MEMBER' ? (wasRemoved(error) ? 'removed' : 'not-member')
      : code === 'CONVERSATION_NOT_FOUND' ? 'not-found' : null;
    if (membership === null) return false;
    this.historyEpoch++;
    const related = new Set([groupId]);
    if (membership === 'removed') {
      const root = this.topicRoots.get(groupId) ?? groupId;
      related.add(root);
      for (const [topic, parent] of this.topicRoots) if (parent === root) related.add(topic);
      this.port.onRemoved?.(groupId, related);
    }
    this.rechecking = false;
    this.reads.clear();
    const entries = { ...this.snapshot.entries };
    for (const id of related) {
      if (id !== groupId && !entries[id]) continue;
      this.rawEntries.delete(id);
      this.mergeEntryNames(id, undefined, true);
      entries[id] = {
        ...EMPTY_HISTORY_PROGRESS,
        historyStatus: 'error',
        membershipStatus: membership,
        historyError: '暂时无法访问群聊。',
        messages: [],
        loadingMore: false,
      };
    }
    this.update({ entries });
    return true;
  }

  deselect(): void {
    this.rechecking = false;
    this.historyEpoch += 1;
    this.reads.clear();
    if (this.snapshot.activeGroupId !== null) this.update({ activeGroupId: null });
  }

  select(groupId: string): Promise<void> {
    if (!groupId) return Promise.resolve();
    this.rechecking = false;
    this.reads.clear();
    return this.reads.run(() => this.loadInitial(groupId));
  }

  private async loadInitial(groupId: string): Promise<void> {
    const epoch = ++this.historyEpoch;
    const prior = this.snapshot.entries[groupId];
    this.update({ activeGroupId: groupId });
    this.entry(groupId, {
      ...EMPTY_HISTORY_PROGRESS,
      historyStatus: 'loading',
      historyError: undefined,
      stale: undefined,
      membershipStatus: undefined,
      messages: [],
      loadingMore: false,
    });
    try {
      const page = await this.port.read.history(groupId, ...TAIL_HISTORY_QUERY);
      if (epoch !== this.historyEpoch || this.snapshot.activeGroupId !== groupId) return;
      this.rawEntries.delete(groupId);
      this.mergeEntryNames(groupId, undefined, true);
      this.applyPage(groupId, TAIL_HISTORY_QUERY, page);
      this.retryIncomplete(groupId);
    } catch (error) {
      if (epoch !== this.historyEpoch || this.snapshot.activeGroupId !== groupId) return;
      const refusal = methodRefusal(error);
      if (refusal !== null) {
        this.entry(groupId, prior && prior.historyStatus !== 'loading'
          ? { ...prior, loadingMore: false }
          : { historyStatus: 'unread', historyError: undefined, messages: [], nextCursor: null, loadingMore: false });
        this.port.reportUnavailable?.('读取消息', refusal);
        return;
      }
      if (this.rejectMembership(groupId, error)) return;
      if (temporaryHistoryError(error)) this.reads.retry('history');
      if (errorCodeOf(error) === 'DAEMON_UNAVAILABLE' && prior && prior.messages.length > 0) {
        this.entry(groupId, {
          historyStatus: 'error',
          stale: true,
          historyError: `历史消息读取失败：${failureText(error)}`,
          messages: prior.messages,
          nextCursor: prior.nextCursor,
          headCursor: prior.headCursor,
        });
        return;
      }
      this.rawEntries.delete(groupId);
      this.entry(groupId, {
        historyStatus: 'error',
        historyError: `历史消息读取失败：${failureText(error)}`,
        messages: [],
      });
    }
  }

  /**
   * Reads the open group again after its access was lost: it may be back, or the daemon may now know of a removal.
   * A temporary failure is retried like any other read and leaves the page as it was, because it answers neither.
   */
  recheckAccess(): Promise<void> {
    const groupId = this.snapshot.activeGroupId;
    if (!groupId || !this.snapshot.entries[groupId]?.membershipStatus) return Promise.resolve();
    this.rechecking = true;
    return this.reads.request('retry');
  }

  refresh(reload = false): Promise<void> {
    return this.reads.request(reload ? 'retry' : 'history');
  }

  reconcile(): Promise<void> {
    return this.reads.request('reset');
  }

  private applyPage(groupId: string, query: HistoryQuery, page: HistoryPage, older = false): void {
    this.storeRawEntries(groupId, page.entries);
    this.mergeEntryNames(groupId, page.memberNames);
    this.entry(groupId, {
      ...applyHistoryPage(this.snapshot.entries[groupId], query, page, older),
      messages: mergeGroupMessages([], this.rawEntries.get(groupId) ?? [], groupId, this.context, this.port.identity),
      historyStatus: 'ready', historyError: undefined, stale: undefined, membershipStatus: undefined, loadingMore: false,
    });
  }

  private retryIncomplete(groupId: string): void {
    if (historyNeedsRetry(this.snapshot.entries[groupId]) && !this.reads.retry('history')) {
      this.entry(groupId, { historyError: HISTORY_RETRY_NOTICE, stale: true });
    }
  }

  private async readUpdates(kind: HistoryRefresh): Promise<void> {
    const groupId = this.snapshot.activeGroupId;
    const entry = groupId ? this.snapshot.entries[groupId] : undefined;
    if (!groupId || !entry || (entry.membershipStatus && kind !== 'retry' && !this.rechecking)) return;
    const epoch = this.historyEpoch;
    const fresh = () => epoch === this.historyEpoch && this.snapshot.activeGroupId === groupId;
    const reset = kind === 'reset' || (kind === 'retry' && !historyNeedsRetry(entry));
    const retry = reset ? 'reset' : 'history';
    const access = this.reads.observePages(fresh);
    try {
      const incomplete = await refreshHistory({
        read: (...query) => access.read(() => this.port.read.history(groupId, ...query)),
        current: () => this.snapshot.entries[groupId],
        fresh,
        apply: (query, page) => this.applyPage(groupId, query, page, query[1] === 'older'),
        replace: ({ pages, progress }) => {
          this.rawEntries.delete(groupId);
          this.mergeEntryNames(groupId, undefined, true);
          for (const page of pages) {
            this.storeRawEntries(groupId, page.entries);
            this.mergeEntryNames(groupId, page.memberNames);
          }
          this.entry(groupId, {
            ...progress, loadingMore: this.snapshot.entries[groupId].loadingMore === true,
            historyStatus: 'ready', historyError: undefined, stale: undefined, membershipStatus: undefined,
            messages: mergeGroupMessages([], this.rawEntries.get(groupId) ?? [], groupId, this.context, this.port.identity),
          });
        },
      }, reset, entry.messages);
      if (!fresh()) return;
      if (!incomplete) this.reads.settled();
      else if (!this.reads.retry(retry)) this.entry(groupId, { historyError: HISTORY_RETRY_NOTICE, stale: true });
    } catch (error) {
      if (!fresh() || access.superseded(error) || this.rejectMembership(groupId, error)) return;
      const refusal = methodRefusal(error);
      if (refusal !== null) {
        if (kind === 'retry') this.port.reportUnavailable?.('读取消息', refusal);
        return;
      }
      if (temporaryHistoryError(error)) this.reads.retry(retry);
      if (this.rechecking && entry.membershipStatus) return;
      this.entry(groupId, { historyError: `消息更新失败：${failureText(error)}`, stale: true });
    }
  }

  loadMore(groupId: string): Promise<void> {
    const entry = this.snapshot.entries[groupId];
    if (this.snapshot.activeGroupId !== groupId || !entry?.nextCursor || entry.loadingMore || entry.historyStatus !== 'ready') {
      return Promise.resolve();
    }
    return this.reads.loadOlder(async () => {
      const epoch = this.historyEpoch;
      const cursor = this.snapshot.entries[groupId].nextCursor;
      if (!cursor) return;
      const access = this.reads.beginAccess();
      const query = [cursor, 'older'] as const;
      this.entry(groupId, { loadingMore: true, historyError: undefined });
      try {
        const page = await this.port.read.history(groupId, ...query);
        if (epoch !== this.historyEpoch) return;
        if (page.recordAvailable !== false && page.pageCompleteness !== 'syncing') access.granted();
        this.applyPage(groupId, query, page, true);
        this.retryIncomplete(groupId);
      } catch (error) {
        if (epoch !== this.historyEpoch) return;
        if (access.superseded(error)) {
          this.entry(groupId, { loadingMore: false });
          return;
        }
        if (this.rejectMembership(groupId, error)) return;
        const refusal = methodRefusal(error);
        this.entry(groupId, { loadingMore: false });
        if (refusal !== null) this.port.reportUnavailable?.('读取消息', refusal);
        else if (errorCodeOf(error) === 'INVALID_ARGUMENT') void this.reconcile();
        else {
          this.entry(groupId, { historyError: `历史消息读取失败：${failureText(error)}`, stale: true });
          if (temporaryHistoryError(error)) {
            this.entry(groupId, rememberOlderRead(this.snapshot.entries[groupId], query));
            this.reads.retry('history');
          }
        }
      }
    });
  }

  async refreshList(): Promise<void> {
    await this.port.refreshDirectory?.();
  }

  resolveMemberName(groupId: string, memberId: string): string {
    return resolveGroupMemberName(memberId, {
      identity: this.port.identity,
      members: this.context.membersByGroup[groupId],
      targets: this.context.targets,
      entryNames: this.context.entryNamesByGroup[groupId],
    });
  }
}

/** Builds one group chat controller per injected capability generation. */
export function useGroupChat(
  port: GroupChatPort | undefined,
  groups: readonly GroupHead[],
  targets: readonly GroupTargetNameSource[],
): GroupChatController | null {
  const controller = useMemo(
    () => (port ? new GroupChatController(port) : null),
    [port],
  );
  useEffect(() => {
    controller?.setContext(groups, targets);
  }, [controller, groups, targets]);
  useEffect(() => () => controller?.deselect(), [controller]);
  return controller;
}
