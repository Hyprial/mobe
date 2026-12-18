/**
 * Decision record (ordinary connected chat controller, 2026-11-05)
- A single tab-local recovery key belongs to the sending target across selections.
  Abandoning it releases every affected target. Unknown sends are never replayed.
- Only an eligible target can start an explicit conversation. Per-connection drafts
  use the send id until the daemon supplies a document id.
- The send id belongs to a peer. Only a listed (peer, send id) can supply the
  document id for history. Prefer the newest head, keeping the first on ties.
  A missing head means unread. Report explicit refusals separately from failures.
- A first send adopts the daemon's conversation id. Keep local rows until
  the tail read succeeds, then merge by message id. Limit background attachment
  to six reads with delays of 2, 4, 8, 16 and 32 seconds. Return stale attempts
  to the budget. Refusals stop attachment. A user read can start a new budget.
- For member chats, keep the unsent draft when the first inbound message assigns
  a document. Retry an initial transport loss on at most two normal poll ticks.
  After a quiet forward poll, check the latest page for late arrivals without
  moving either pagination boundary or adding a timer.
- Reopening a conversation keeps the messages this tab sent (`delivery:
  'sent'`), including ones sent while the reopen was loading: every write after
  the await merges the current entry's sent rows with those taken before it, by
  id. A failed reopen therefore does not make a sent message vanish.
- A recovered acceptance names the stored send id. It selects the target that
  holds that id, else the directory head's peer, else the dispatching target
  when that target still has no conversation; otherwise it is only a notice.
  When several targets hold or list the stored id, the dispatching target wins.
- An open that still finds no document keeps the local sent messages of an
  entry that is waiting for its document, instead of clearing them.
- A history entry carrying `bodyOmitted` is shown as a message whose body was
  not recorded; the field, not an empty `message`, decides it. An entry with an
  empty `message` and no `bodyOmitted` renders as any other entry: the record
  answered no reason, so the page claims none.
- Nothing is selected automatically. With a trusted send capability, a target
  without a discovered conversation can start one; reads follow acceptance.
- The target directory is not the chat list: the view lists discovered conversations
  and explicitly opened targets. Opening an empty chat creates no daemon conversation.
- Conversation discovery selects the newest visible conversation. History pages
  consume daemon cursors only; a refresh or selection invalidates late pages.
- Reads are generation-fenced per target: selecting another target or starting a
  new directory read invalidates late responses. Failures carry the wire code and
  request id when the transport provides one; the page never invents a payload.
- Send results keep the #2441 invariants: one dispatch per intent, accepted means
  the daemon durably accepted the operation key (not peer delivery), unknown
  keeps the recovery key and never resends, and a refusal without a pending
  operation leaves the draft in place. A declared admission refusal
  (`refused`, e.g. AGENT_ADDRESS_RETIRED) is a definitive failure whose key the
  adapter already cleared, so it never marks the tab recovery-pending.
- Report pre-dispatch refusals via reportUnavailable. Preserve the composer and
  previous messages. Unknown discovery stays unknown, including mobile catalogs
  without message.query. A refused target read remains a visible load failure.
 */

import { isCanonicalUserUri } from '../../../lib/user-address';
import { ClientError, methodRefusal, TransportError } from '../../../client';
import type { UnavailableDetail } from '../../../components/notifications';
import type { ConversationMessage, SessionTarget } from '../../../state/gui-view-model';
import type { OperationStatus } from '../../../state/operation-lifecycle';
import {
  CHAT_SEND_PENDING_NOTICE,
  CHAT_SEND_UNKNOWN_NOTICE,
  isCanonicalAgentUri,
  isChatSendMethodRefused,
  type ChatSendApi,
} from './daemon-api';
import { type ConversationHead, type ConversationKind, type ConversationPage, type GroupHead, type HistoryPage, type HistoryMode, type QueryEntry } from './message-read-api';
import { applyHistoryPage, EMPTY_HISTORY_PROGRESS, nextHistoryQuery, TAIL_HISTORY_QUERY, type HistoryProgress } from './history-progress';
import { documentKey, readDirectoryPages } from './directory/pages';
import { sendSessionsFromMessages } from './send-session-selection';
import type { TabDrafts } from './tab-drafts';
import { DirectDrafts, clearAcceptedDraft, type ComposerDrafts, type RecapDraft } from './composer-draft';
import { mergeMessages, readDirectTargets, targetOf, type Reader, type ConnectedChatTargetRow, type ReadChatTargets } from './direct-targets';

export const CONNECTED_CHAT_RECOVERY_PENDING_NOTICE =
  '本标签页还有一个未结算的发送操作键；只能按键查询，不会自动重发。';
export const CONNECTED_CHAT_ABANDONED_NOTICE =
  '已放弃本地恢复键；本次没有重发，也不代表那次发送失败。';


export interface ConnectedChatPort {
  readonly draftStore?: TabDrafts;
  readonly targets?: ReadChatTargets;
  readonly query?: (view: 'inbox' | 'outbox') => Promise<readonly QueryEntry[]>;
  readonly conversations?: (cursor?: string, kinds?: readonly ConversationKind[]) => Promise<ConversationPage>;
  readonly includeGroups?: boolean;
  readonly history?: (documentId: string, cursor?: string, mode?: HistoryMode) => Promise<HistoryPage>;
  readonly send?: ChatSendApi;
  /** Raised when the user operates a read or send that the composition refused before dispatch. */
  readonly reportUnavailable?: (subject: string, detail: UnavailableDetail) => void;
  /** Trusted host identity; used only to label the reader's own messages. */
  readonly identity?: string;
  readonly isCurrentSession?: () => boolean;
}

export interface ConnectedChatOperation {
  readonly targetId: string;
  readonly requestId: string;
  readonly status: OperationStatus;
  readonly canRetry: false;
  readonly error?: string;
}

export interface ConnectedChatEntry extends HistoryProgress {
  /** The id `message.send` takes; also the session selector's value. */
  readonly conversationId: string | null;
  /** The conversation document (`c.` id) history is read from; null until a directory head names it. */
  readonly documentId?: string | null;
  readonly historyStatus: 'loading' | 'ready' | 'error' | 'unconfirmed' | 'new' | 'unread';
  readonly historyError?: string;
  readonly messages: readonly ConversationMessage[];
  readonly loadingMore?: boolean;
  readonly operation?: ConnectedChatOperation;
  /** Exact wire copy for the active dispatch; never a claim of delivery. */
  readonly notice?: string;
}

export interface ConnectedChatSnapshot extends ComposerDrafts {
  readonly participant?: string;
  readonly status: 'loading' | 'ready' | 'error';
  readonly targetRefresh?: { status: 'loading' } | { status: 'error'; error: string };
  readonly error?: string;
  /** Page-level notice outside the selected object (directory/recovery). */
  readonly notice?: string;
  readonly directoryNotice?: string;
  readonly targets: readonly SessionTarget[];
  readonly sessions: readonly ConversationHead[];
  readonly groups: readonly GroupHead[];
  readonly groupsUnknown: boolean;
  readonly conversationTargetIds: readonly string[];
  readonly activeTargetId: string | null;
  /** A tab-local operation key is still unsettled; only a key lookup may close it. */
  readonly recoveryPending: boolean;
  /** A start-up discovery read was refused: a target without a conversation is not known to have none. */
  readonly conversationsUnknown: boolean;
  readonly entries: Readonly<Record<string, ConnectedChatEntry>>;
}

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
  get localInboxUri(): string | undefined {
    return this.port.isCurrentSession?.() === false ? undefined : this.localUser;
  }
  private get reader(): Reader {
    return { participant: this.snapshot.participant, identity: this.port.identity, localUser: this.localUser };
  }
  private refreshEpoch?: number;
  private checkRecentAt?: number;
  private resumeRead?: { epoch: number; left: number };
  /** (peer, send id) → attach budget of an entry waiting for its document. */
  private attaching = new Map<string, AttachBudget>();
  private directoryRefused = false;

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

  getStoredDraft = (targetId: string): ComposerDrafts & { conversationId?: string; ambiguous?: boolean } => {
    const defaultConversationId = this.conversations.get(targetId);
    const ids = [...new Set([
      defaultConversationId,
      this.snapshot.entries[targetId]?.conversationId,
      ...this.tabDrafts.savedIds(targetId),
      ...this.tabDrafts.ids(targetId),
    ].filter((id): id is string => Boolean(id)))].filter(id =>
      id === defaultConversationId || this.hasListedSession(targetId, id));
    const records = ids.flatMap(conversationId => {
      const inMemory = this.tabDrafts.read(targetId, conversationId);
      const stored = inMemory ?? this.port.draftStore?.read(['direct', targetId, conversationId]);
      return stored ? [{ conversationId, stored }] : [];
    });
    if (records.length > 1) return { drafts: {}, recapDrafts: {}, ambiguous: true };
    const record = records[0];
    return record
      ? { conversationId: record.conversationId, drafts: { [targetId]: record.stored.text }, recapDrafts: { [targetId]: record.stored.recap } }
      : { conversationId: defaultConversationId, drafts: {}, recapDrafts: {} };
  };

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  start(): Promise<void> {
    return (this.started ??= this.initialize());
  }

  /** Re-runs the directory read after a visible failure; never a silent retry. */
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
      const { eligible, localUser } = await readDirectTargets(this.port.targets, this.port.identity);
      if (epoch !== this.targetEpoch) return;
      this.eligible = eligible;
      this.localUser = localUser;
      this.update({
        targets: eligible.map(targetOf), targetRefresh: undefined,
        sessions: this.snapshot.sessions.filter(head => !head.peer.startsWith('user:')
          || eligible.some(row => row.targetUri === head.peer)),
      });
    } catch (error) {
      if (epoch === this.targetEpoch) {
        this.eligible = this.eligible.filter(row => row.targetKind === 'agent');
        this.localUser = undefined;
        this.update({
          targets: this.eligible.map(targetOf),
          sessions: this.snapshot.sessions.filter(head => !head.peer.startsWith('user:')),
          targetRefresh: { status: 'error', error: `聊天对象读取失败：${failureText(error)}` },
        });
      }
    }
  }

  private async initialize(): Promise<void> {
    this.targetEpoch += 1;
    const epoch = ++this.startEpoch;
    this.beginDirectoryRead();
    this.historyEpoch += 1;
    this.update({ status: 'loading', error: undefined, targetRefresh: undefined, conversationsUnknown: false });
    this.conversations.clear();
    this.documents.clear();
    this.directoryRefused = false;
    this.eligible = [];
    const { targets, query, send } = this.port;
    let directory;
    try {
      directory = targets ? await readDirectTargets(targets, this.port.identity) : { eligible: [] };
    } catch (error) {
      if (epoch !== this.startEpoch) return;
      this.update({
        status: 'error', targets: [],
        error: `聊天对象读取失败：${failureText(error)}`,
      });
      return;
    }
    if (epoch !== this.startEpoch) return;
    const { eligible, localUser } = directory;
    this.localUser = localUser;
    this.eligible = eligible;
    this.update({ targets: eligible.map(targetOf), error: undefined, sessions: [], groups: [], groupsUnknown: false, conversationTargetIds: [] });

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
    const selected = new Set<string>();
    for (const session of dir.sessions) {
      this.documents.set(documentKey(session.peer, session.conversationId), session.documentId);
      this.tabDrafts.listed(session.peer, session.conversationId);
      if (!partial && source !== 'lookup' && !selected.has(session.peer)) this.conversations.set(session.peer, session.conversationId);
      selected.add(session.peer);
    }
    if (partial) {
      this.update({ groupsUnknown: true });
      return;
    }
    this.update({
      ...dir, ...(!dir.groupsUnknown ? { directoryNotice: undefined } : {}),
      ...(source === 'refresh' ? { conversationTargetIds: [...this.conversations.keys()] } : {}),
    });
  }

  /** Reads every `conversations.list` page; null when `fresh` turned false meanwhile. */
  private async readDirectory(fresh: () => boolean): Promise<Directory | null> {
    const list = this.port.conversations;
    if (!list) return { sessions: [], groups: [], groupsUnknown: false };
    const dir = await readDirectoryPages(list, this.port.includeGroups, fresh);
    if (!dir || !fresh()) return null;
    return {
      ...dir, sessions: dir.sessions.filter(row => !this.port.targets || this.eligible.some(target => target.targetUri === row.peer)),
    };
  }

  private knownDocument(targetId: string, conversationId: string): string | null {
    return this.documents.get(documentKey(targetId, conversationId)) ?? null;
  }

  /** The document of a target's send id; re-reads the directory once when it is not known yet. */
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
    return this.snapshot.targets.some(target => target.id === targetId);
  }

  private hasListedSession(targetId: string, conversationId?: string): boolean {
    return this.snapshot.sessions.some(row =>
      row.peer === targetId && (conversationId === undefined || row.conversationId === conversationId));
  }

  private canAddress(targetId: string, conversationId?: string | null): boolean {
    if (this.port.targets) return this.knownTarget(targetId);
    return conversationId !== null && conversationId !== '' && isCanonicalAgentUri(targetId)
      && this.hasListedSession(targetId, conversationId);
  }

  /** Re-reads only the stored operation key; it never dispatches a send. */
  async recover(epoch = this.startEpoch): Promise<void> {
    const send = this.port.send;
    if (!send || this.port.isCurrentSession?.() === false) return;
    const generation = ++this.recoveryEpoch;
    const result = await send.recover().catch(() => undefined);
    if (!result || epoch !== this.startEpoch || generation !== this.recoveryEpoch
      || this.port.isCurrentSession?.() === false) return;
    if (result.status === 'idle') {
      this.pendingOwner = null;
      this.update({
        recoveryPending: false,
        ...(this.recoveryOwnsNotice ? { notice: undefined } : {}),
      });
      this.recoveryOwnsNotice = false;
      return;
    }
    if (result.status === 'accepted') {
      const owner = this.pendingOwner;
      this.pendingOwner = null;
      this.update({
        recoveryPending: false,
        ...(this.recoveryOwnsNotice ? { notice: undefined } : {}),
      });
      this.recoveryOwnsNotice = false;
      const holders = [...this.conversations.entries()]
        .filter(([, conversationId]) => conversationId === result.conversationId).map(([targetId]) => targetId);
      const listed = this.snapshot.sessions
        .filter(row => row.conversationId === result.conversationId).map(row => row.peer);
      const unstarted = owner !== null && (this.snapshot.entries[owner]?.conversationId ?? null) === null
        ? [owner] : [];
      const candidates = [...holders, ...listed, ...unstarted]
        .filter(id => this.canAddress(id, result.conversationId));
      const target = candidates.find(id => id === owner) ?? candidates[0];
      if (target) {
        this.conversations.set(target, result.conversationId);
        this.attaching.set(documentKey(target, result.conversationId), { reads: 0, dueAtMs: 0 });
        if (this.knownTarget(target)) this.select(target);
        else this.selectConversation(target, result.conversationId);
        this.entry(target, {
          operation: {
            targetId: target, requestId: result.operationKey,
            status: 'success', canRetry: false,
          },
          notice: result.notice,
        });
        return;
      }
      if (owner && this.canAddress(owner)) {
        this.entry(owner, { notice: result.notice });
      } else this.update({ notice: result.notice });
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

  /** Explicit owner cancel of the tab-local key; it never claims the send failed. */
  abandon(): void {
    if (this.port.isCurrentSession?.() === false) return;
    this.recoveryEpoch += 1;
    this.pendingOwner = null;
    this.recoveryOwnsNotice = false;
    this.port.send?.clear('cancelled');
    const released: Record<string, ConnectedChatEntry> = {};
    for (const [targetId, entry] of Object.entries(this.snapshot.entries)) {
      if (!heldByAbandonedKey(entry)) continue;
      released[targetId] = {
        ...entry, operation: undefined, notice: CONNECTED_CHAT_ABANDONED_NOTICE,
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

  deselect(): void {
    this.historyEpoch += 1;
    if (this.snapshot.activeTargetId !== null) this.update({ activeTargetId: null });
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
    if (this.port.targets && !this.knownTarget(targetId)) return;
    this.update({ activeTargetId: targetId });
    const explicitConversationId = draftId && (
      draftId === this.conversations.get(targetId) || this.hasListedSession(targetId, draftId)
    ) ? draftId : null;
    const conversationId = mode === 'new' ? null : explicitConversationId ?? this.conversations.get(targetId) ?? null;
    if (conversationId) {
      void this.loadHistory(targetId, conversationId);
      return;
    }
    this.historyEpoch += 1;
    if (draftId && this.attaching.has(documentKey(targetId, draftId))) {
      void this.loadHistory(targetId, draftId);
      return;
    }
    this.switchDraft(targetId, draftId ?? null);
    this.entry(targetId, {
      ...EMPTY_HISTORY_PROGRESS,
      conversationId: draftId ?? null, documentId: null,
      historyStatus: draftId ? 'new' : this.unstartedStatus(),
      historyError: undefined, messages: [], loadingMore: false,
    });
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
      this.entry(peer, { notice: undefined, operation: undefined });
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
    if (this.port.targets && !this.knownTarget(targetId)) return;
    this.conversations.set(targetId, conversationId);
    this.update({ activeTargetId: targetId });
    void this.loadHistory(targetId, conversationId);
  }

  setRecapDraft = (targetId: string, value: RecapDraft): void => {
    const id = this.snapshot.entries[targetId]?.conversationId;
    if (id) this.port.draftStore?.save(['direct', targetId, id], this.snapshot.drafts[targetId] ?? '', value);
    this.update({ recapDrafts: { ...this.snapshot.recapDrafts, [targetId]: value } });
  };

  setDraft = (targetId: string, value: string): void => {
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
    if (!this.canAddress(targetId, conversationId) || entry.operation?.status === 'in-flight' || text.trim().length === 0) return;
    const submitted = this.snapshot;
    const kind = options?.kind;
    const tags = options?.tags && options.tags.length > 0 ? [...options.tags] : undefined;
    const previousStatus = entry.operation?.status;
    this.entry(targetId, { operation: { targetId, requestId: '', status: 'in-flight', canRetry: false }, notice: undefined });
    const settleDraft = conversationId ? this.port.draftStore?.sending(['direct', targetId, conversationId]) : undefined;
    const outcome = await send.send({
      to: [targetId], message: text,
      ...(conversationId === null ? {} : { conversationId }), ...(kind ? { kind } : {}), ...(tags ? { tags } : {}),
    });
    settleDraft?.(outcome.status);
    if (this.port.isCurrentSession?.() === false) return;
    if (this.port.targets && !this.knownTarget(targetId)) return;
    if ((this.snapshot.entries[targetId]?.conversationId ?? null) !== conversationId) {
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
      if (waiting) this.attaching.set(documentKey(targetId, adopted), { reads: 0, dueAtMs: 0 });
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
        messages: [...(this.snapshot.entries[targetId]?.messages ?? []), {
          id: outcome.messageId, targetId, author: 'user', authorId: this.port.identity,
          createdAt: new Date().toISOString(), text, delivery: 'sent',
          ...(kind === 'recap' ? { blockKind: 'recap' as const } : {}), ...(tags ? { tags } : {}),
        }],
      });
      this.update(clearAcceptedDraft(this.snapshot, submitted, targetId));
      if (waiting && this.snapshot.activeTargetId === targetId) void this.refresh();
      if (rereads && this.snapshot.activeTargetId === targetId) void this.loadHistory(targetId, adopted);
      return;
    }
    if (isChatSendMethodRefused(outcome)) {
      this.entry(targetId, {
        operation: { targetId, requestId: '', status: 'not-sent', canRetry: false },
        notice: undefined,
      });
      this.port.reportUnavailable?.('发送消息', { code: outcome.code, source: outcome.source });
      return;
    }
    if (outcome.reason === 'pending-operation' && previousStatus === 'unknown') {
      this.entry(targetId, { operation: entry.operation, notice: outcome.notice });
      return;
    }
    if (outcome.reason === 'pending-operation'
      && this.snapshot.entries[targetId]?.operation?.status === 'unknown') {
      this.entry(targetId, { notice: outcome.notice });
      return;
    }
    if (outcome.status === 'refused') {
      this.entry(targetId, {
        operation: {
          targetId, requestId: outcome.operationKey, status: 'definitive-failure',
          canRetry: false, error: outcome.notice,
        },
        notice: outcome.notice,
      });
      return;
    }
    if (outcome.status === 'unknown') {
      this.pendingOwner = targetId;
      this.update({ recoveryPending: true });
      this.entry(targetId, {
        operation: {
          targetId, requestId: outcome.operationKey, status: 'unknown',
          canRetry: false, error: outcome.notice,
        },
        notice: CHAT_SEND_UNKNOWN_NOTICE,
      });
      return;
    }
    this.entry(targetId, {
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

  private async loadHistory(targetId: string, conversationId: string, retries = 2): Promise<void> {
    const history = this.port.history;
    const epoch = ++this.historyEpoch;
    const prior = this.snapshot.entries[targetId];
    this.resumeRead = undefined;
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
    const restored = (kept: ConnectedChatEntry): ConnectedChatEntry => {
      const ids = new Set(kept.messages.map(row => row.id));
      return {
        ...kept, loadingMore: false,
        messages: [...kept.messages, ...sentRows().filter(row => !ids.has(row.id))],
      };
    };
    const known = this.knownDocument(targetId, conversationId);
    const lookup: DocumentLookup = known ? { status: 'found', documentId: known } : await this.documentOf(targetId, conversationId);
    if (epoch !== this.historyEpoch || lookup.status === 'stale') return;
    if (lookup.status !== 'found') {
      if (budget) this.attaching.set(key, { reads: 1, dueAtMs: Date.now() + ATTACH_FIRST_DELAY_MS });
      const refusal = lookup.status === 'failed' ? methodRefusal(lookup.error) : null;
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
      if (epoch !== this.historyEpoch || !this.activeReader()) return;
      this.attaching.delete(key);
      this.entry(targetId, {
        ...applyHistoryPage(EMPTY_HISTORY_PROGRESS, TAIL_HISTORY_QUERY, page),
        conversationId, historyStatus: 'ready',
        messages: mergeMessages(sentRows(), page.entries, targetId, this.reader),
      });
    } catch (error) {
      if (epoch !== this.historyEpoch || !this.activeReader()) return;
      const refusal = methodRefusal(error);
      if (refusal !== null) {
        this.entry(targetId, prior?.conversationId === conversationId && prior.historyStatus !== 'loading'
          ? restored(prior)
          : { conversationId, historyStatus: 'unread', historyError: undefined, messages: sentRows(), nextCursor: null, loadingMore: false });
        this.port.reportUnavailable?.('读取消息', refusal);
        return;
      }
      if (retries && !budget && isCanonicalUserUri(targetId) && error instanceof TransportError
        && (error.kind === 'network' || error.kind === 'timeout')) {
        this.resumeRead = { epoch, left: retries - 1 };
      }
      this.entry(targetId, {
        conversationId, historyStatus: 'error', messages: sentRows(),
        historyError: `历史消息读取失败：${failureText(error)}`,
      });
    }
  }

  async refresh(reload = false): Promise<void> {
    const targetId = this.snapshot.activeTargetId;
    const entry = targetId ? this.snapshot.entries[targetId] : undefined;
    const history = this.port.history;
    if (!targetId || !history || !entry || !this.activeReader()) return;
    const conversationId = entry.conversationId;
    if (conversationId && reload && (entry.historyStatus !== 'ready' || !entry.pendingHistory?.size)) {
      await this.loadHistory(targetId, conversationId);
      return;
    }
    const epoch = this.historyEpoch;
    if (this.refreshEpoch === epoch || entry.loadingMore) return;
    const human = isCanonicalUserUri(targetId);
    if (human && this.port.targets && !this.knownTarget(targetId)) return;
    if (conversationId && entry.historyStatus === 'error' && this.resumeRead?.epoch === epoch) {
      await this.loadHistory(targetId, conversationId, this.resumeRead.left);
      return;
    }
    this.refreshEpoch = epoch;
    try {
      if (!conversationId) {
        if (!targetId.startsWith('user:') || !this.port.conversations || this.directoryRefused
          || !this.knownTarget(targetId) || this.snapshot.recoveryPending || entry.operation?.status === 'in-flight') return;
        const listAt = this.beginDirectoryRead();
        const fresh = () => listAt === this.directoryEpoch && epoch === this.historyEpoch && this.snapshot.activeTargetId === targetId
          && this.activeReader()
          && this.snapshot.entries[targetId] === entry && this.knownTarget(targetId);
        const directory = await this.readDirectory(fresh);
        if (!directory || !fresh()) return;
        const head = directory.sessions.find(row => row.peer === targetId);
        this.applyDirectory(directory, head ? 'refresh' : 'lookup');
        if (head) await this.loadHistory(targetId, head.conversationId);
        return;
      }
      const budget = entry.historyStatus === 'unread' ? this.attaching.get(documentKey(targetId, conversationId)) : undefined;
      if (budget) {
        await this.attach(targetId, conversationId, budget, history);
        return;
      }
      if (entry.historyStatus !== 'ready' || !entry.documentId) return;
      const recent = human && this.checkRecentAt === epoch && !entry.pendingHistory?.size;
      const query = nextHistoryQuery(entry, entry.headCursor && !recent ? [entry.headCursor, 'after'] : TAIL_HISTORY_QUERY);
      const page = await history(entry.documentId, ...query);
      if (epoch !== this.historyEpoch || this.snapshot.activeTargetId !== targetId || !this.activeReader()
        || (human && this.port.targets && !this.knownTarget(targetId))) return;
      const current = this.snapshot.entries[targetId];
      if (current?.conversationId !== conversationId || current.historyStatus !== 'ready') return;
      const idle = human && query[1] === 'after' && !page.entries.length && !page.nextCursor;
      this.checkRecentAt = idle ? epoch : undefined;
      this.entry(targetId, {
        ...applyHistoryPage(current, query, page),
        ...(recent || idle ? { headCursor: current.headCursor, nextCursor: current.nextCursor, historyEmpty: false } : {}),
        messages: mergeMessages(current.messages, page.entries, targetId, this.reader),
        historyError: undefined,
      });
    } catch (error) {
      if (epoch !== this.historyEpoch || this.snapshot.activeTargetId !== targetId || !this.activeReader()) return;
      const refusal = reload ? methodRefusal(error) : null;
      if (refusal !== null) this.port.reportUnavailable?.('读取消息', refusal);
      else this.historyReadFailed(targetId, error, `消息更新失败：${failureText(error)}`);
    } finally {
      if (this.refreshEpoch === epoch) this.refreshEpoch = undefined;
    }
  }

  private historyReadFailed(targetId: string, error: unknown, historyError: string, loadingOlder = false): void {
    const revoked = error instanceof ClientError && ['CONVERSATION_NOT_FOUND', 'CONVERSATION_NOT_MEMBER'].includes(error.code);
    this.entry(targetId, revoked
      ? { ...EMPTY_HISTORY_PROGRESS, historyStatus: 'error', historyError, messages: [], loadingMore: false }
      : { historyError, ...(loadingOlder ? { loadingMore: false } : {}) });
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
    const fresh = () => epoch === this.historyEpoch && this.snapshot.activeTargetId === targetId
      && this.snapshot.entries[targetId]?.conversationId === conversationId;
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
          documentId: lookup.documentId, historyStatus: 'ready', historyError: undefined,
          messages: mergeMessages(this.snapshot.entries[targetId].messages, page.entries, targetId, this.reader),
        });
        return;
      } catch (error) {
        if (!fresh()) { budget.reads -= 1; return; }
        if (methodRefusal(error) !== null) { this.attaching.delete(key); return; }
        failure = `历史消息读取失败：${failureText(error)}`;
      }
    }
    if (budget.reads < ATTACH_READS) {
      budget.dueAtMs = Date.now() + ATTACH_FIRST_DELAY_MS * 2 ** (budget.reads - 1);
      return;
    }
    this.entry(targetId, {
      historyStatus: 'error',
      historyError: failure ?? `会话目录里还没有这段会话，暂时读不到历史消息。`,
    });
  }

  async loadMore(targetId: string): Promise<void> {
    const history = this.port.history;
    const entry = this.snapshot.entries[targetId];
    if (!history || this.snapshot.activeTargetId !== targetId || !entry?.documentId
      || !entry.nextCursor || entry.loadingMore || entry.historyStatus !== 'ready') return;
    const epoch = this.historyEpoch;
    const query = [entry.nextCursor, 'older'] as const;
    this.entry(targetId, { loadingMore: true, historyError: undefined });
    try {
      const page = await history(entry.documentId, ...query);
      const current = this.snapshot.entries[targetId];
      if (epoch !== this.historyEpoch || current.historyStatus !== 'ready') return;
      this.entry(targetId, {
        ...applyHistoryPage(current, query, page, true),
        loadingMore: false,
        messages: mergeMessages(current.messages, page.entries, targetId, this.reader),
      });
    } catch (error) {
      if (epoch !== this.historyEpoch || this.snapshot.entries[targetId].historyStatus !== 'ready') return;
      const refusal = methodRefusal(error);
      if (refusal !== null) {
        this.entry(targetId, { loadingMore: false });
        this.port.reportUnavailable?.('读取消息', refusal);
        return;
      }
      this.historyReadFailed(targetId, error, `历史消息读取失败：${failureText(error)}`, true);
    }
  }
}
