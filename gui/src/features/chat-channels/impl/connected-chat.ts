/**
 * Direct chat keeps the send id (`conversationId`) and the history document id
 * (`documentId`) separately. The document comes from `conversations.list` for
 * the exact peer/send-id pair. An absent head leaves history unread. A failed
 * directory read surfaces an error, and admission refusals use the notifier.
 * `message.query` is optional for clients whose catalog cannot serve it (#569).
 *
 * Opening reads the tail. Updates, reconciliation and older pages share a
 * selection-scoped queue. A first-send document gets up to six directory
 * attempts, with backoff while that chat is selected. For a member's first
 * history read, allow two automatic retries. An empty forward update checks
 * the tail for late arrivals without changing the loaded page boundaries.
 *
 * Only an eligible target can start a conversation or send. A listed head whose peer is not an eligible target
 * (an agent no longer in the directory, a person this connection cannot message) stays listed and opens
 * read-only: a conversation the user has is never hidden (#1487, 2026-12-20). A pending send belongs to
 * its original selection. An accepted receipt adds a row by message id, and
 * history takes precedence for that id. Sending never confirms the history.
 * Unknown sends hold the original tab-local lookup key and are never replayed
 * (#2441). A refusal leaves the draft available for editing.
 */

import { isCanonicalUserUri } from '../../../lib/user-address';
import { ClientError, methodRefusal } from '../../../client';
import type { ConversationMessage } from '../../../state/gui-view-model';
import type { ConnectedChatPort, ConnectedChatEntry, ConnectedChatSnapshot } from './connected-chat-types';
export type { ConnectedChatPort, ConnectedChatEntry, ConnectedChatSnapshot, ConnectedChatOperation } from './connected-chat-types';
import { CHAT_SEND_PENDING_NOTICE, CHAT_SEND_UNKNOWN_NOTICE, isCanonicalAgentUri, isChatSendMethodRefused } from './daemon-api';
import type { HistoryPage } from './message-read-api';
import { applyHistoryPage, EMPTY_HISTORY_PROGRESS, HISTORY_RETRY_NOTICE, historyNeedsRetry, rememberOlderRead, TAIL_HISTORY_QUERY, type HistoryQuery } from './history-progress';
import { HistoryQueue, historyErrorCode, temporaryHistoryError, type HistoryRefresh } from './history-queue';
import { refreshHistory, restoreHistory } from './history-read';
import { appendReceipt, matchesPendingReceipt, pendingMessage } from './pending-message';
import { TemporaryHumanTargets } from './directory/people';
import { documentKey, mergeGroups, newestSessions, readDirectoryPages } from './directory/pages';
import { DirectoryNotices } from './directory/notices';
import { sendSessionsFromMessages } from './send-session-selection';
import { DirectDrafts, clearAcceptedDraft, type RecapDraft } from './composer-draft';
import { mergeMessages, readDirectTargets, targetOf, type Reader, type ConnectedChatTargetRow } from './direct-targets';

export const CONNECTED_CHAT_RECOVERY_PENDING_NOTICE =
  '本标签页还有一个未结算的发送操作键；只能按键查询，不会自动重发。';
export const CONNECTED_CHAT_ABANDONED_NOTICE =
  '已放弃本地恢复键；本次没有重发，也不代表那次发送失败。';

const EMPTY_ENTRY: ConnectedChatEntry = {
  conversationId: null, historyStatus: 'unconfirmed', messages: [],
};

const ATTACH_READS = 6;
const ATTACH_FIRST_DELAY_MS = 2_000;

type DocumentLookup =
  | { readonly status: 'found'; readonly documentId: string }
  | { readonly status: 'absent' }
  | { readonly status: 'failed'; readonly error: unknown }
  | { readonly status: 'stale' };

interface AttachBudget { reads: number; dueAtMs: number }

function failureText(error: unknown): string {
  if (error instanceof ClientError) {
    const requestId = error.diagnostics.requestId;
    return requestId ? `${error.code}（请求 ${requestId}）` : error.code;
  }
  return error instanceof Error && error.message ? error.message : '读取失败';
}

/** Local state that exists only because the tab still held the operation key. */
function heldByAbandonedKey(entry: ConnectedChatEntry): boolean {
  if (entry.operation?.status === 'unknown') return true;
  return entry.operation?.status === 'not-sent'
    && entry.operation.error === CHAT_SEND_PENDING_NOTICE;
}

type Directory = Pick<ConnectedChatSnapshot, 'participant' | 'sessions' | 'groups' | 'groupsUnknown'>;

/** Owns chat read/send projection; components stay controlled and stateless. */
export class ConnectedChatController {
  private snapshot: ConnectedChatSnapshot = {
    status: 'loading', targets: [], sessions: [], groups: [], groupsUnknown: false, conversationTargetIds: [], activeTargetId: null, drafts: {}, recapDrafts: {}, entries: {}, recoveryPending: false,
    conversationsUnknown: false,
  };
  private listeners = new Set<() => void>();
  private started?: Promise<void>;
  private startEpoch = 0;
  private targetEpoch = 0;
  private directoryEpoch = 0;
  private opening?: { id: string; result: Promise<void> };
  private historyEpoch = 0;
  private recoveryEpoch = 0;
  private recovering?: { epoch: number; key: string | null; result: Promise<void> };
  /** Target whose dispatch left the tab holding the operation key, if this tab sent it. */
  private pendingOwner: string | null = null;
  /** The page notice currently shown was produced by key recovery, so settling clears it. */
  private recoveryOwnsNotice = false;
  readonly tabDrafts = new DirectDrafts();
  private conversations = new Map<string, string>();
  /** (peer, send id) → document id, filled only from `conversations.list` heads. */
  private documents = new Map<string, string>();
  private eligible: readonly ConnectedChatTargetRow[] = [];
  private localUser?: string;
  private readonly people = new TemporaryHumanTargets(() => this.port);
  readonly createDraftSelection = this.people.createDraftSelection;
  readonly confirmLocalInbox = this.people.confirm;
  readonly setTemporaryHumanTargets = this.people.set;
  readonly clearTemporaryHumanTargets = this.people.clear;
  get localInboxUri(): string | undefined {
    if (this.port.isCurrentSession?.() === false) return undefined;
    return this.port.targets ? this.localUser : this.people.localUser;
  }
  private get reader(): Reader {
    return { participant: this.snapshot.participant, identity: this.port.identity, localUser: this.localInboxUri };
  }
  private memberRetries = 0;
  private readonly reads = new HistoryQueue(kind => this.readUpdates(kind));
  private attachTimer?: ReturnType<typeof setTimeout>;
  private discovery?: AttachBudget;
  /** (peer, send id) → attach budget of an entry waiting for its document. */
  private attaching = new Map<string, AttachBudget>();
  private directoryRefused = false;
  private readonly notices = new DirectoryNotices(() => { if (this.snapshot.status !== 'loading') void this.refreshDirectory(); });
  readonly directoryChanged = () => this.notices.changed();
  readonly directoryUnwatched = () => this.notices.stop();

  constructor(private readonly port: ConnectedChatPort) {
    port.draftStore?.onDiscard(address => {
      if (!address) {
        this.tabDrafts.forget();
        this.update({ drafts: {}, recapDrafts: {} });
      } else if (address[0] === 'direct') {
        const [, peer, id] = address;
        this.tabDrafts.forget(peer, id);
        if (this.snapshot.entries[peer]?.conversationId === id) {
          this.update(clearAcceptedDraft(this.snapshot, this.snapshot, peer));
        }
      }
    });
  }

  getSnapshot = (): ConnectedChatSnapshot => this.snapshot;

  getStoredDraft = (targetId: string) => this.tabDrafts.storedFor(
    targetId, this.conversations.get(targetId), this.snapshot.entries[targetId]?.conversationId,
    id => this.hasListedSession(targetId, id), this.port.draftStore,
  );

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  start(): Promise<void> {
    return (this.started ??= this.initialize());
  }

  retry(): Promise<void> {
    this.started = this.initialize();
    return this.started;
  }

  private update(change: Partial<ConnectedChatSnapshot>): void {
    this.snapshot = { ...this.snapshot, ...change };
    this.listeners.forEach(listener => listener());
  }

  private entry(targetId: string, change: Partial<ConnectedChatEntry>): void {
    this.update({
      entries: {
        ...this.snapshot.entries,
        [targetId]: { ...(this.snapshot.entries[targetId] ?? EMPTY_ENTRY), ...change },
      },
    });
  }

  async refreshTargets(): Promise<void> {
    if (!this.port.targets || !this.started || this.snapshot.status === 'error') return;
    const epoch = ++this.targetEpoch;
    this.update({ targetRefresh: { status: 'loading' } });
    try {
      if (this.snapshot.status === 'loading') await this.started;
      if (epoch !== this.targetEpoch) return;
      if (this.snapshot.status !== 'ready') {
        this.update({ targetRefresh: undefined });
        return;
      }
      const { eligible, localUser, listing } = await readDirectTargets(this.port.targets, this.port.identity);
      if (epoch !== this.targetEpoch) return;
      this.eligible = eligible;
      this.localUser = localUser;
      this.update({ targets: eligible.map(targetOf), listing, targetRefresh: undefined });
    } catch (error) {
      if (epoch === this.targetEpoch) {
        this.eligible = this.eligible.filter(row => row.targetKind === 'agent');
        this.localUser = undefined;
        this.update({
          targets: this.eligible.map(targetOf),
          targetRefresh: { status: 'error', error: `聊天对象读取失败：${failureText(error)}` },
        });
      }
    }
  }

  private async initialize(): Promise<void> {
    this.people.clear();
    this.targetEpoch += 1;
    const epoch = ++this.startEpoch;
    this.beginDirectoryRead();
    this.resetReads();
    this.update({ status: 'loading', error: undefined, targetRefresh: undefined, conversationsUnknown: false });
    this.conversations.clear();
    this.documents.clear();
    this.directoryRefused = false;
    this.eligible = [];
    const { targets, query, send } = this.port;
    let directory;
    try {
      directory = targets ? await readDirectTargets(targets, this.port.identity) : { eligible: [], listing: undefined };
    } catch (error) {
      if (epoch !== this.startEpoch) return;
      this.update({
        status: 'error', targets: [],
        error: `聊天对象读取失败：${failureText(error)}`,
      });
      return;
    }
    if (epoch !== this.startEpoch) return;
    const { eligible, localUser, listing } = directory;
    this.localUser = localUser;
    this.eligible = eligible;
    this.update({ targets: eligible.map(targetOf), listing, error: undefined, sessions: [], groups: [], groupsUnknown: false, conversationTargetIds: [] });

    let notice: string | undefined;
    let directoryNotice: string | undefined;
    let unknown = query === undefined;
    if (query) try {
      const [inbox, outbox] = await Promise.all([query('inbox'), query('outbox')]);
      if (epoch !== this.startEpoch) return;
      for (const session of sendSessionsFromMessages([...inbox, ...outbox], eligible)) {
        if (!this.conversations.has(session.targetUri)) {
          this.conversations.set(session.targetUri, session.conversationId);
        }
      }
    } catch (error) {
      if (epoch !== this.startEpoch) return;
      if (methodRefusal(error) === null) notice = `最近会话读取失败：${failureText(error)}`;
      else unknown = true;
    }
    if (this.port.conversations) {
      try {
        const dir = await this.readDirectory(() => epoch === this.startEpoch);
        if (dir === null || epoch !== this.startEpoch) return;
        this.applyDirectory(dir, 'startup');
      } catch (error) {
        if (epoch !== this.startEpoch) return;
        if (methodRefusal(error) === null) {
          directoryNotice = `会话目录读取失败：${failureText(error)}`;
        } else {
          unknown = true;
          this.directoryRefused = true;
        }
        if (this.port.includeGroups) this.update({ groupsUnknown: true });
      }
    }
    if (epoch !== this.startEpoch) return;
    this.update({ status: 'ready', notice, directoryNotice, conversationsUnknown: unknown, conversationTargetIds: [...this.conversations.keys()] });
    if (send && this.port.isCurrentSession?.() !== false) {
      this.update({ recoveryPending: send.pendingOperationKey() !== null });
      await this.recover(epoch);
    }
  }

  private beginDirectoryRead(): number {
    this.opening = undefined;
    return ++this.directoryEpoch;
  }

  private applyDirectory(dir: Directory, source: 'startup' | 'refresh' | 'lookup'): void {
    const partial = dir.groupsUnknown && source !== 'startup';
    if (!dir.groupsUnknown && this.port.isCurrentSession?.() !== false) {
      this.port.draftStore?.allow(dir.sessions, dir.groups);
    }
    const sessions = partial ? newestSessions([...this.snapshot.sessions, ...dir.sessions]) : dir.sessions;
    for (const session of sessions) {
      this.documents.set(documentKey(session.peer, session.conversationId), session.documentId);
    }
    const selected = new Set<string>();
    for (const session of dir.sessions) {
      this.tabDrafts.listed(session.peer, session.conversationId);
      const canSelect = partial ? !this.conversations.has(session.peer) : source !== 'lookup';
      if (canSelect && !selected.has(session.peer)) {
        this.conversations.set(session.peer, session.conversationId);
      }
      selected.add(session.peer);
    }
    if (partial) {
      this.update({
        groupsUnknown: true,
        sessions,
        groups: mergeGroups(this.snapshot.groups, dir.groups),
        conversationTargetIds: [...this.conversations.keys()],
      });
      return;
    }
    this.update({
      ...dir, ...(!dir.groupsUnknown ? { directoryNotice: undefined } : {}),
      ...(source === 'refresh' ? { conversationTargetIds: [...this.conversations.keys()] } : {}),
    });
  }

  private async readDirectory(fresh: () => boolean): Promise<Directory | null> {
    const list = this.port.conversations;
    if (!list) return { sessions: [], groups: [], groupsUnknown: false };
    const epoch = this.directoryEpoch;
    const dir = await this.notices.read(
      () => readDirectoryPages(list, this.port.includeGroups, fresh), () => epoch === this.directoryEpoch && fresh(),
    );
    if (!dir || !fresh()) return null;
    return dir;
  }

  private knownDocument(targetId: string, conversationId: string): string | null {
    return this.documents.get(documentKey(targetId, conversationId)) ?? null;
  }

  private async documentOf(targetId: string, conversationId: string): Promise<DocumentLookup> {
    const known = this.knownDocument(targetId, conversationId);
    if (known) return { status: 'found', documentId: known };
    if (!this.port.conversations) return { status: 'absent' };
    const epoch = this.startEpoch;
    const listAt = this.beginDirectoryRead();
    const historyAt = this.historyEpoch;
    const current = () => epoch === this.startEpoch && historyAt === this.historyEpoch
      && this.activeReader();
    try {
      const dir = await this.readDirectory(current);
      if (!dir || !current()) return { status: 'stale' };
      if (listAt === this.directoryEpoch) this.applyDirectory(dir, 'lookup');
    } catch (error) {
      if (!current()) return { status: 'stale' };
      if (listAt === this.directoryEpoch) {
        if (methodRefusal(error) !== null) this.directoryRefused = true;
        return { status: 'failed', error };
      }
    }
    const found = this.knownDocument(targetId, conversationId);
    return found ? { status: 'found', documentId: found } : { status: 'absent' };
  }

  private knownTarget(targetId: string): boolean {
    return Boolean(this.people.get(targetId)) || this.snapshot.targets.some(target => target.id === targetId);
  }

  private hasListedSession(targetId: string, conversationId?: string): boolean {
    return this.snapshot.sessions.some(row =>
      row.peer === targetId && (conversationId === undefined || row.conversationId === conversationId));
  }

  private canAddress(targetId: string, conversationId?: string | null): boolean {
    if (this.port.targets || isCanonicalUserUri(targetId)) return this.knownTarget(targetId);
    return conversationId !== null && conversationId !== '' && isCanonicalAgentUri(targetId)
      && this.hasListedSession(targetId, conversationId);
  }

  recover(epoch = this.startEpoch): Promise<void> {
    if (!this.port.send || this.port.isCurrentSession?.() === false) return Promise.resolve();
    const key = this.port.send.pendingOperationKey();
    const active = this.recovering;
    if (active?.epoch === epoch && (active.key === key || key === null)) return active.result;
    const result = this.lookupReceipt(epoch).finally(() => {
      if (this.recovering?.result === result) this.recovering = undefined;
    });
    this.recovering = { epoch, key, result };
    return result;
  }

  private async lookupReceipt(epoch: number): Promise<void> {
    const send = this.port.send;
    if (!send) return;
    const generation = ++this.recoveryEpoch;
    const result = await send.recover().catch(() => undefined);
    if (!result || epoch !== this.startEpoch || generation !== this.recoveryEpoch
      || this.port.isCurrentSession?.() === false) return;
    if (result.status === 'idle' || result.status === 'accepted') {
      const owner = this.pendingOwner;
      this.pendingOwner = null;
      this.update({
        recoveryPending: false,
        ...(this.recoveryOwnsNotice ? { notice: undefined } : {}),
      });
      this.recoveryOwnsNotice = false;
      if (result.status === 'idle') return;
      const holders = [...this.conversations.entries()]
        .filter(([, conversationId]) => conversationId === result.conversationId).map(([targetId]) => targetId);
      const listed = this.snapshot.sessions
        .filter(row => row.conversationId === result.conversationId).map(row => row.peer);
      const target = owner === null
        ? [...holders, ...listed].find(id => this.canAddress(id, result.conversationId))
        : matchesPendingReceipt(this.snapshot.entries[owner], result.operationKey, result.conversationId) ? owner : undefined;
      if (target) {
        const previous = this.snapshot.entries[target];
        const pending = previous?.operation?.requestId === result.operationKey ? previous.pendingMessage : undefined;
        this.conversations.set(target, result.conversationId);
        this.attaching.set(documentKey(target, result.conversationId), { reads: 0, dueAtMs: 0 });
        if (owner === null || (target === this.snapshot.activeTargetId && this.canAddress(target, result.conversationId))) {
          if (this.knownTarget(target)) this.select(target);
          else this.selectConversation(target, result.conversationId);
        }
        const entry = this.snapshot.entries[target];
        this.entry(target, {
          conversationId: result.conversationId,
          operation: { targetId: target, requestId: result.operationKey, status: 'success', canRetry: false },
          pendingMessage: undefined,
          ...(entry && pending ? { messages: appendReceipt(entry.messages, { ...pending, id: result.messageId, delivery: 'sent' }) } : {}),
          notice: result.notice,
        });
        return;
      }
      this.update({ notice: result.notice });
      return;
    }
    if (result.status === 'unknown') {
      this.recoveryOwnsNotice = true;
      this.update({ recoveryPending: true, notice: result.notice });
      if (this.pendingOwner && this.canAddress(this.pendingOwner)) {
        this.entry(this.pendingOwner, { notice: result.notice });
      }
    }
  }

  abandon(): void {
    if (this.port.isCurrentSession?.() === false) return;
    this.recoveryEpoch += 1;
    this.recovering = undefined;
    this.pendingOwner = null;
    this.recoveryOwnsNotice = false;
    this.port.send?.clear('cancelled');
    const released: Record<string, ConnectedChatEntry> = {};
    for (const [targetId, entry] of Object.entries(this.snapshot.entries)) {
      if (!heldByAbandonedKey(entry)) continue;
      released[targetId] = {
        ...entry, operation: undefined, pendingMessage: undefined, notice: CONNECTED_CHAT_ABANDONED_NOTICE,
      };
    }
    this.update({
      recoveryPending: false,
      notice: CONNECTED_CHAT_ABANDONED_NOTICE,
      ...(Object.keys(released).length > 0
        ? { entries: { ...this.snapshot.entries, ...released } } : {}),
    });
  }

  private canStartConversation(): boolean {
    return this.port.send !== undefined
      && typeof this.port.identity === 'string'
      && this.port.identity.length > 0;
  }

  private unstartedStatus(): 'new' | 'unconfirmed' | 'unread' {
    if (this.snapshot.conversationsUnknown) return 'unread';
    return this.canStartConversation() ? 'new' : 'unconfirmed';
  }

  private resetReads(): void {
    this.historyEpoch += 1;
    this.reads.clear();
    this.discovery = undefined;
    clearTimeout(this.attachTimer);
  }

  deselect(): void {
    this.resetReads();
    if (this.snapshot.activeTargetId !== null) this.update({ activeTargetId: null });
  }

  close(): void {
    this.people.clear();
    this.deselect();
    for (const [targetId, entry] of Object.entries(this.snapshot.entries)) {
      if (entry.pendingMessage) this.entry(targetId, { pendingMessage: undefined });
    }
  }

  private openHistory(targetId: string, conversationId: string): Promise<void> {
    this.resetReads();
    return this.reads.run(() => this.loadHistory(targetId, conversationId));
  }

  refreshDirectory(openingId?: string): Promise<void> {
    if (!this.port.conversations || this.snapshot.status === 'error') return Promise.resolve();
    if (openingId && this.opening?.id === openingId) return this.opening.result;
    const result = this.refreshList();
    this.opening = openingId ? { id: openingId, result } : undefined;
    return result;
  }

  private async refreshList(): Promise<void> {
    const start = this.startEpoch;
    const epoch = this.beginDirectoryRead();
    const fresh = () => start === this.startEpoch && epoch === this.directoryEpoch
      && this.activeReader();
    try {
      if (this.snapshot.status === 'loading' && this.started) await this.started;
      if (!fresh() || this.snapshot.status === 'error') return;
      const dir = await this.readDirectory(fresh);
      if (dir === null || !fresh()) return;
      if (!dir.groupsUnknown) this.directoryRefused = false;
      this.applyDirectory(dir, 'refresh');
    } catch (error) {
      if (!fresh()) return;
      const refusal = methodRefusal(error);
      if (refusal !== null) {
        this.directoryRefused = true;
        this.port.reportUnavailable?.('读取消息', refusal);
      }
      if (this.port.includeGroups) this.update({ groupsUnknown: true });
    } finally {
      if (epoch === this.directoryEpoch) this.opening = undefined;
    }
  }

  select(targetId: string, mode?: 'new', draftId?: string): void {
    if (this.port.targets) {
      if (!this.knownTarget(targetId) && !this.hasListedSession(targetId)) return;
    } else if (isCanonicalUserUri(targetId) && !this.knownTarget(targetId)) return;
    this.update({ activeTargetId: targetId });
    const explicitConversationId = draftId && (
      draftId === this.conversations.get(targetId) || this.hasListedSession(targetId, draftId)
    ) ? draftId : null;
    const conversationId = mode === 'new' ? null : explicitConversationId ?? this.conversations.get(targetId) ?? null;
    if (conversationId) {
      void this.openHistory(targetId, conversationId);
      return;
    }
    this.resetReads();
    if (draftId && this.attaching.has(documentKey(targetId, draftId))) {
      void this.openHistory(targetId, draftId);
      return;
    }
    this.switchDraft(targetId, draftId ?? null);
    this.entry(targetId, {
      ...EMPTY_HISTORY_PROGRESS,
      conversationId: draftId ?? null, documentId: null,
      historyStatus: draftId ? 'new' : this.unstartedStatus(),
      historyError: undefined, messages: [], loadingMore: false,
    });
    if (!draftId && isCanonicalUserUri(targetId) && this.knownTarget(targetId) && !this.directoryRefused) {
      this.discovery = { reads: 1, dueAtMs: 0 };
      this.scheduleAttach(this.discovery);
    }
  }

  private switchDraft(peer: string, id: string | null): void {
    const old = this.snapshot.entries[peer];
    if ((old?.conversationId ?? null) === id) return;
    if (!isCanonicalAgentUri(peer) && !(this.port.draftStore && this.hasListedSession(peer))) return;
    if (id && old?.conversationId === null && isCanonicalUserUri(peer) && this.hasListedSession(peer, id)) {
      const text = this.snapshot.drafts[peer] ?? '';
      const recap = this.snapshot.recapDrafts[peer];
      if (text || recap?.enabled || recap?.tags) {
        this.port.draftStore?.save(['direct', peer, id], text, recap);
        return;
      }
    }
    if (old || this.tabDrafts.ids(peer).includes(id ?? '')) {
      this.update(this.tabDrafts.switchTo(this.snapshot, peer, old?.conversationId ?? null, id));
      this.entry(peer, { notice: undefined, operation: undefined, pendingMessage: undefined });
    }
    if (!id || this.snapshot.drafts[peer] || this.snapshot.recapDrafts[peer]) return;
    const restored = this.port.draftStore?.read(['direct', peer, id]);
    if (restored) this.update({
      drafts: { ...this.snapshot.drafts, [peer]: restored.text },
      recapDrafts: { ...this.snapshot.recapDrafts, [peer]: restored.recap },
    });
  }

  selectConversation(targetId: string, conversationId: string): void {
    if (!this.hasListedSession(targetId, conversationId)) return;
    this.conversations.set(targetId, conversationId);
    this.update({ activeTargetId: targetId });
    void this.openHistory(targetId, conversationId);
  }

  setRecapDraft = (targetId: string, value: RecapDraft): void => {
    if (!this.port.targets && isCanonicalUserUri(targetId) && !this.people.get(targetId)) return;
    const id = this.snapshot.entries[targetId]?.conversationId;
    if (id) this.port.draftStore?.save(['direct', targetId, id], this.snapshot.drafts[targetId] ?? '', value);
    this.update({ recapDrafts: { ...this.snapshot.recapDrafts, [targetId]: value } });
  };

  setDraft = (targetId: string, value: string): void => {
    if (!this.port.targets && isCanonicalUserUri(targetId) && !this.people.get(targetId)) return;
    const id = this.snapshot.entries[targetId]?.conversationId;
    if (id) this.port.draftStore?.save(['direct', targetId, id], value, this.snapshot.recapDrafts[targetId]);
    this.update({ drafts: { ...this.snapshot.drafts, [targetId]: value } });
  };

  async send(
    targetId: string, text: string, options?: { readonly kind?: 'message' | 'recap'; readonly tags?: readonly string[] },
  ): Promise<void> {
    const send = this.port.send;
    const entry = this.snapshot.entries[targetId] ?? EMPTY_ENTRY;
    const conversationId = entry.conversationId;
    if (!send || !this.port.identity || this.port.isCurrentSession?.() === false) return;
    if (!this.port.targets && this.snapshot.activeTargetId !== targetId) return;
    if (!this.canAddress(targetId, conversationId) || entry.historyRevoked
      || entry.operation?.status === 'in-flight' || text.trim().length === 0) return;
    if (!this.port.targets && isCanonicalUserUri(targetId) && !await this.people.verify(targetId, this.getSnapshot)) return;
    const pending = pendingMessage(targetId, this.port.identity, text);
    const submitted = this.snapshot;
    const kind = options?.kind;
    const tags = options?.tags && options.tags.length > 0 ? [...options.tags] : undefined;
    const previousStatus = entry.operation?.status;
    this.entry(targetId, { pendingMessage: pending, operation: { targetId, requestId: pending.id, status: 'in-flight', canRetry: false }, notice: undefined });
    const settleDraft = conversationId ? this.port.draftStore?.sending(['direct', targetId, conversationId]) : undefined;
    const outcome = await send.send({
      to: [targetId], message: text,
      ...(conversationId === null ? {} : { conversationId }), ...(kind ? { kind } : {}), ...(tags ? { tags } : {}),
    });
    settleDraft?.(outcome.status);
    if (this.port.isCurrentSession?.() === false) return;
    const dispatch = this.snapshot.entries[targetId];
    if (outcome.status === 'unknown') {
      this.pendingOwner = targetId;
      this.update({ recoveryPending: true });
    }
    if ((dispatch?.conversationId ?? null) !== conversationId || dispatch?.operation?.requestId !== pending.id
      || dispatch.historyRevoked) {
      if (conversationId && outcome.status === 'accepted') this.tabDrafts.clearSubmitted(targetId, conversationId, submitted);
      return;
    }
    if (outcome.status === 'accepted') {
      const adopted = outcome.conversationId;
      const current = this.snapshot.entries[targetId] ?? EMPTY_ENTRY;
      const read = current.conversationId === adopted && typeof current.documentId === 'string';
      const kept = current.conversationId === adopted
        && (current.historyStatus === 'error' || current.historyStatus === 'loading');
      const historyStatus = read && current.historyStatus === 'ready' ? 'ready' : kept ? current.historyStatus : 'unread';
      const waiting = historyStatus === 'unread';
      const rereads = current.conversationId === adopted && current.historyStatus === 'error';
      this.pendingOwner = null;
      this.conversations.set(targetId, adopted);
      if (waiting) {
        if (this.snapshot.activeTargetId === targetId && this.discovery) {
          clearTimeout(this.attachTimer);
          this.discovery = undefined;
        }
        this.attaching.set(documentKey(targetId, adopted), { reads: 0, dueAtMs: 0 });
      }
      this.update({ recoveryPending: false });
      this.entry(targetId, {
        ...(current.conversationId === adopted ? {} : EMPTY_HISTORY_PROGRESS),
        conversationId: adopted,
        documentId: read ? current.documentId : this.knownDocument(targetId, adopted),
        historyStatus,
        operation: {
          targetId, requestId: outcome.operationKey, status: 'success', canRetry: false,
        },
        notice: undefined,
        pendingMessage: undefined,
        messages: appendReceipt(current.messages, {
          ...pending, id: outcome.messageId, delivery: 'sent',
          ...(kind === 'recap' ? { blockKind: 'recap' as const } : {}), ...(tags ? { tags } : {}),
        }),
      });
      this.update(clearAcceptedDraft(this.snapshot, submitted, targetId));
      if (waiting && this.snapshot.activeTargetId === targetId) void this.refresh();
      if (rereads && this.snapshot.activeTargetId === targetId) void this.refresh(true);
      return;
    }
    if (isChatSendMethodRefused(outcome)) {
      this.entry(targetId, {
        pendingMessage: undefined,
        operation: { targetId, requestId: '', status: 'not-sent', canRetry: false },
        notice: undefined,
      });
      this.port.reportUnavailable?.('发送消息', { code: outcome.code, source: outcome.source });
      return;
    }
    if (outcome.reason === 'pending-operation' && previousStatus === 'unknown') {
      this.entry(targetId, { operation: entry.operation, pendingMessage: entry.pendingMessage, notice: outcome.notice });
      return;
    }
    if (outcome.status === 'refused') {
      this.entry(targetId, {
        pendingMessage: undefined,
        operation: {
          targetId, requestId: outcome.operationKey, status: 'definitive-failure',
          canRetry: false, error: outcome.notice,
        },
        notice: outcome.notice,
      });
      return;
    }
    if (outcome.status === 'unknown') {
      this.entry(targetId, {
        pendingMessage: dispatch.pendingMessage ? { ...pending, delivery: 'unknown' } : undefined,
        operation: {
          targetId, requestId: outcome.operationKey, status: 'unknown',
          canRetry: false, error: outcome.notice,
        },
        notice: CHAT_SEND_UNKNOWN_NOTICE,
      });
      return;
    }
    this.entry(targetId, {
      pendingMessage: undefined,
      operation: {
        targetId, requestId: '', status: outcome.reason === 'store-failed'
          || outcome.reason === 'capability-unavailable'
          ? 'definitive-failure' : 'not-sent',
        canRetry: false, error: outcome.notice,
      },
      notice: outcome.notice,
    });
  }

  private activeReader(): boolean {
    return !this.port.identity || this.port.isCurrentSession?.() !== false;
  }

  private async loadHistory(targetId: string, conversationId: string): Promise<void> {
    const history = this.port.history;
    const epoch = ++this.historyEpoch;
    this.memberRetries = 0;
    const prior = this.snapshot.entries[targetId];
    this.switchDraft(targetId, conversationId);
    if (!history) {
      this.entry(targetId, { ...EMPTY_HISTORY_PROGRESS, conversationId, documentId: null, historyStatus: 'unconfirmed', messages: [], loadingMore: false });
      return;
    }
    this.entry(targetId, {
      ...EMPTY_HISTORY_PROGRESS,
      conversationId, documentId: null, historyStatus: 'loading', historyError: undefined, messages: [], loadingMore: false,
    });
    const key = documentKey(targetId, conversationId);
    const budget = this.attaching.get(key);
    const local = prior?.conversationId === conversationId
      ? prior.messages.filter(row => row.delivery === 'sent') : [];
    const sentRows = (): ConversationMessage[] => {
      const ids = new Set(local.map(row => row.id));
      const now = this.snapshot.entries[targetId];
      const added = now?.conversationId === conversationId
        ? now.messages.filter(row => row.delivery === 'sent' && !ids.has(row.id)) : [];
      return [...local, ...added];
    };
    const restored = (kept: ConnectedChatEntry) => restoreHistory(kept, sentRows());
    const known = this.knownDocument(targetId, conversationId);
    const lookup: DocumentLookup = known ? { status: 'found', documentId: known } : await this.documentOf(targetId, conversationId);
    if (!this.isReading(targetId, epoch) || lookup.status === 'stale') return;
    if (lookup.status !== 'found') {
      const refusal = lookup.status === 'failed' ? methodRefusal(lookup.error) : null;
      if (budget && refusal === null) {
        budget.reads = 1;
        this.scheduleAttach(budget);
      }
      if (lookup.status === 'failed' && refusal === null) {
        this.entry(targetId, {
          conversationId, historyStatus: 'error', messages: sentRows(),
          historyError: `会话目录读取失败：${failureText(lookup.error)}`,
        });
        return;
      }
      this.entry(targetId, refusal !== null && budget === undefined
        && prior?.conversationId === conversationId && prior.historyStatus !== 'loading'
        ? restored(prior)
        : { conversationId, historyStatus: 'unread', messages: sentRows() });
      if (refusal !== null) this.port.reportUnavailable?.('读取消息', refusal);
      return;
    }
    const documentId = lookup.documentId;
    this.entry(targetId, { documentId });
    try {
      const page = await history(documentId, ...TAIL_HISTORY_QUERY);
      if (!this.isReading(targetId, epoch)) return;
      this.attaching.delete(key);
      this.entry(targetId, { messages: sentRows() });
      this.applyPage(targetId, TAIL_HISTORY_QUERY, page);
      if (historyNeedsRetry(this.snapshot.entries[targetId])) this.reads.retry('history');
    } catch (error) {
      if (!this.isReading(targetId, epoch)) return;
      const refusal = methodRefusal(error);
      if (refusal !== null) {
        this.entry(targetId, prior?.conversationId === conversationId && prior.historyStatus !== 'loading'
          ? restored(prior)
          : { conversationId, historyStatus: 'unread', historyError: undefined, messages: sentRows(), nextCursor: null, loadingMore: false });
        this.port.reportUnavailable?.('读取消息', refusal);
        return;
      }
      if (temporaryHistoryError(error) && isCanonicalUserUri(targetId)) this.memberRetries = 2;
      this.entry(targetId, { historyStatus: 'error', messages: sentRows() });
      this.historyReadFailed(targetId, error, `历史消息读取失败：${failureText(error)}`);
      if (temporaryHistoryError(error)) this.reads.retry('history');
    }
  }

  refresh(reload = false): Promise<void> { return this.reads.request(reload ? 'retry' : 'history'); }

  reconcile(): Promise<void> { return this.reads.request('reset'); }

  private async readUpdates(kind: HistoryRefresh): Promise<void> {
    const targetId = this.snapshot.activeTargetId;
    const entry = targetId ? this.snapshot.entries[targetId] : undefined;
    const history = this.port.history;
    if (!targetId || !history || !entry || !this.isReading(targetId, this.historyEpoch)) return;
    const { conversationId, documentId } = entry;
    const member = isCanonicalUserUri(targetId);
    const recovering = member && documentId && entry.historyStatus === 'error';
    if (recovering && kind !== 'retry') {
      if (!this.memberRetries) return;
      this.memberRetries -= 1;
    }
    const epoch = this.historyEpoch;
    const fresh = () => this.isReading(targetId, epoch) && this.snapshot.entries[targetId]?.conversationId === conversationId;
    const reset = kind === 'reset' || (kind === 'retry' && !historyNeedsRetry(entry));
    const retry = reset ? 'reset' : 'history';
    const access = this.reads.observePages(fresh);
    try {
      if (!conversationId) {
        await this.findDirectDocument(targetId, entry, fresh);
        return;
      }
      if (entry.historyStatus === 'new' || (entry.historyRevoked && kind !== 'retry')) return;
      const budget = !documentId || entry.historyStatus === 'unread'
        ? this.attaching.get(documentKey(targetId, conversationId)) : undefined;
      if (budget && kind !== 'retry') {
        await this.attach(targetId, conversationId, budget, history);
        return;
      }
      if (!documentId) {
        if (kind === 'retry') await this.loadHistory(targetId, conversationId);
        return;
      }
      const incomplete = await refreshHistory({
        read: (...query) => access.read(() => history(documentId, ...query)),
        current: () => this.snapshot.entries[targetId],
        fresh,
        apply: (query, page) => this.applyPage(targetId, query, page, query[1] === 'older'),
        mergeRecent: member ? page => this.entry(targetId, {
          messages: mergeMessages(this.snapshot.entries[targetId].messages, page.entries, targetId, this.reader),
        }) : undefined,
        replace: ({ pages, progress }) => this.entry(targetId, {
          ...progress, loadingMore: this.snapshot.entries[targetId].loadingMore === true,
          historyStatus: 'ready', historyError: undefined, historyRevoked: undefined,
          messages: mergeMessages(this.snapshot.entries[targetId].messages.filter(row => row.delivery === 'sent'),
            pages.flatMap(page => page.entries), targetId, this.reader),
        }),
      }, reset, entry.messages);
      if (!fresh()) return;
      if (!incomplete) this.reads.settled();
      else if (!this.reads.retry(retry)) this.entry(targetId, { historyError: HISTORY_RETRY_NOTICE });
    } catch (error) {
      if (!fresh() || access.superseded(error)) return;
      const refusal = methodRefusal(error);
      if (refusal !== null) {
        if (kind === 'retry') this.port.reportUnavailable?.('读取消息', refusal);
        return;
      }
      this.historyReadFailed(targetId, error, `消息更新失败：${failureText(error)}`);
      if (recovering && (!temporaryHistoryError(error) || !this.memberRetries)) this.reads.settled();
      else if (temporaryHistoryError(error)) this.reads.retry(retry);
    }
  }

  private async findDirectDocument(targetId: string, entry: ConnectedChatEntry, fresh: () => boolean): Promise<void> {
    if (!targetId.startsWith('user:') || !this.port.conversations || this.directoryRefused
      || !this.knownTarget(targetId) || this.snapshot.recoveryPending || entry.operation?.status === 'in-flight') return;
    const listAt = this.beginDirectoryRead();
    const current = () => listAt === this.directoryEpoch && fresh() && this.snapshot.entries[targetId] === entry;
    const directory = await this.readDirectory(current);
    if (!directory || !current()) return;
    const head = directory.sessions.find(row => row.peer === targetId);
    this.applyDirectory(directory, head ? 'refresh' : 'lookup');
    if (head) {
      clearTimeout(this.attachTimer);
      this.discovery = undefined;
      await this.loadHistory(targetId, head.conversationId);
    } else if (this.discovery && ++this.discovery.reads < ATTACH_READS) this.scheduleAttach(this.discovery);
  }

  private isReading(targetId: string, epoch: number): boolean {
    return epoch === this.historyEpoch && this.snapshot.activeTargetId === targetId && this.port.isCurrentSession?.() !== false
      && (!this.port.targets || !isCanonicalUserUri(targetId) || this.knownTarget(targetId) || this.hasListedSession(targetId));
  }

  private applyPage(targetId: string, query: HistoryQuery, page: HistoryPage, older = false): void {
    const current = this.snapshot.entries[targetId];
    this.entry(targetId, {
      ...applyHistoryPage(current, query, page, older),
      historyStatus: 'ready', historyError: undefined, historyRevoked: undefined, loadingMore: false,
      messages: mergeMessages(current.messages, page.entries, targetId, this.reader),
    });
    if (older && historyNeedsRetry(this.snapshot.entries[targetId])) this.reads.retry('history');
  }

  observeRecheck(documentId: string) {
    const { activeTargetId: id } = this.snapshot;
    const epoch = this.historyEpoch;
    return this.reads.observeRecheck(
      () => !!id && this.isReading(id, epoch) && this.snapshot.entries[id]?.documentId === documentId,
      error => {
        if (!id) return;
        this.historyReadFailed(id, error, '暂时无法访问对话。');
        void this.refresh(true);
      },
    );
  }

  private historyReadFailed(targetId: string, error: unknown, historyError: string, loadingOlder = false): void {
    const code = historyErrorCode(error);
    const revoked = code === 'CONVERSATION_NOT_FOUND' || code === 'CONVERSATION_NOT_MEMBER';
    if (revoked) {
      this.historyEpoch++;
      this.reads.clear();
    }
    this.entry(targetId, revoked
      ? { ...EMPTY_HISTORY_PROGRESS, historyStatus: 'error', historyRevoked: true, historyError,
        messages: [], pendingMessage: undefined, loadingMore: false }
      : { historyError, ...(loadingOlder ? { loadingMore: false } : {}) });
  }

  private scheduleAttach(budget: AttachBudget): void {
    const delay = ATTACH_FIRST_DELAY_MS * 2 ** (budget.reads - 1);
    budget.dueAtMs = Date.now() + delay;
    clearTimeout(this.attachTimer);
    this.attachTimer = setTimeout(() => {
      if (typeof document === 'undefined' || document.visibilityState !== 'hidden') void this.refresh();
    }, delay);
  }

  /** One budgeted background attempt to find and read the document of an entry waiting for it. */
  private async attach(
    targetId: string,
    conversationId: string,
    budget: AttachBudget,
    history: NonNullable<ConnectedChatPort['history']>,
  ): Promise<void> {
    const key = documentKey(targetId, conversationId);
    if (budget.reads >= ATTACH_READS || Date.now() < budget.dueAtMs) return;
    if (this.directoryRefused && this.knownDocument(targetId, conversationId) === null) {
      this.attaching.delete(key);
      return;
    }
    const epoch = this.historyEpoch;
    const fresh = () => this.isReading(targetId, epoch) && this.snapshot.entries[targetId]?.conversationId === conversationId;
    budget.reads += 1;
    const lookup = await this.documentOf(targetId, conversationId);
    if (lookup.status === 'stale' || !fresh()) { budget.reads -= 1; return; }
    let failure: string | null = null;
    if (lookup.status === 'failed') {
      if (methodRefusal(lookup.error) !== null) { this.attaching.delete(key); return; }
      failure = `会话目录读取失败：${failureText(lookup.error)}`;
    }
    if (lookup.status === 'found') {
      try {
        const page = await history(lookup.documentId, ...TAIL_HISTORY_QUERY);
        if (!fresh()) { budget.reads -= 1; return; }
        this.attaching.delete(key);
        this.entry(targetId, {
          ...applyHistoryPage(EMPTY_HISTORY_PROGRESS, TAIL_HISTORY_QUERY, page),
          documentId: lookup.documentId, historyStatus: 'ready', historyError: undefined, historyRevoked: undefined,
          messages: mergeMessages(this.snapshot.entries[targetId].messages, page.entries, targetId, this.reader),
        });
        if (historyNeedsRetry(this.snapshot.entries[targetId])) this.reads.retry('history');
        return;
      } catch (error) {
        if (!fresh()) { budget.reads -= 1; return; }
        if (methodRefusal(error) !== null) { this.attaching.delete(key); return; }
        failure = `历史消息读取失败：${failureText(error)}`;
        const code = historyErrorCode(error);
        if (code === 'CONVERSATION_NOT_FOUND' || code === 'CONVERSATION_NOT_MEMBER') {
          this.attaching.delete(key);
          this.historyReadFailed(targetId, error, failure);
          return;
        }
      }
    }
    if (budget.reads < ATTACH_READS) {
      this.scheduleAttach(budget);
      return;
    }
    this.entry(targetId, {
      historyStatus: 'error',
      historyError: failure ?? `会话目录里还没有这段会话，暂时读不到历史消息。`,
    });
  }

  loadMore(targetId: string): Promise<void> {
    const history = this.port.history;
    const entry = this.snapshot.entries[targetId];
    if (!history || !this.isReading(targetId, this.historyEpoch) || !entry?.nextCursor
      || entry.loadingMore || entry.historyStatus !== 'ready') return Promise.resolve();
    return this.reads.loadOlder(async () => {
      const epoch = this.historyEpoch;
      const { nextCursor, documentId } = this.snapshot.entries[targetId];
      if (!nextCursor || !documentId) return;
      const access = this.reads.beginAccess();
      const query = [nextCursor, 'older'] as const;
      this.entry(targetId, { loadingMore: true, historyError: undefined });
      try {
        const page = await history(documentId, ...query);
        if (!this.isReading(targetId, epoch)) return;
        if (page.recordAvailable !== false && page.pageCompleteness !== 'syncing') access.granted();
        this.applyPage(targetId, query, page, true);
      } catch (error) {
        if (!this.isReading(targetId, epoch)) return;
        this.entry(targetId, { loadingMore: false });
        if (access.superseded(error)) return;
        const refusal = methodRefusal(error);
        if (refusal !== null) this.port.reportUnavailable?.('读取消息', refusal);
        else if (historyErrorCode(error) === 'INVALID_ARGUMENT') void this.reconcile();
        else {
          this.historyReadFailed(targetId, error, `历史消息读取失败：${failureText(error)}`);
          if (temporaryHistoryError(error)) {
            this.entry(targetId, rememberOlderRead(this.snapshot.entries[targetId], query));
            this.reads.retry('history');
          }
        }
      }
    });
  }
}
