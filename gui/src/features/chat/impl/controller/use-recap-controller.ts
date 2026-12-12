/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.6, §3.3):
 * - Recaps are anchored on history rows. Reads follow history refreshes; only the daemon decides eligibility.
 * - This connection-local store retains unsettled operations across route changes, never across reloads. Only the
 *   user's confirmation calls the original request with its existing key. The feed adapter owns the publish key.
 * - A revision conflict updates the displayed record without accepting the tag; the card keeps the input.
 */
import { useEffect, useMemo, useSyncExternalStore } from 'react';
import { ClientError, DomainError, methodRefusal } from '../../../../client';
import type { ConversationsRecapStatusResult } from '../../../../client/generated/types';
import type { UnavailableDetail } from '../../../../components/notifications';
import type { ConversationMessage } from '../../../../state/gui-view-model';
import type { NoticeAction } from '../../../../state/types';
import { createGroupIdempotencyKey } from '../../../chat-channels';
import { FEED_PUBLISH_COPY, type FeedPublishOutcome } from '../../../feed';
import { summarizeReason, type Recap, type RecapActions, type RecapItemModel, type SummarizeModel } from '../message/recap-model';
import type { RecapPorts } from '../ports';

type Report = (subject: string, detail: UnavailableDetail) => void;
type Summary = { readonly phase: 'busy' | 'unknown'; readonly key: string } | null;
type ConfirmShare = Extract<FeedPublishOutcome, { status: 'unknown' }>['confirm'];

interface Snapshot {
  readonly cards: ReadonlyMap<string, RecapItemModel>;
  readonly summarize: SummarizeModel | null;
}

const EMPTY: Snapshot = { cards: new Map(), summarize: null };
const sessions = new WeakMap<RecapPorts, Map<string, RecapSession>>();
const noSubscription = () => () => {};
const emptySnapshot = () => EMPTY;

function usableRecap(value: unknown, previous: Recap): value is Recap {
  if (!value || typeof value !== 'object') return false;
  const recap = value as Partial<Recap>;
  return recap.recapId === previous.recapId && recap.conversationId === previous.conversationId
    && typeof recap.anchorMessageId === 'string' && typeof recap.summary === 'string'
    && Array.isArray(recap.tags) && recap.tags.every(tag => typeof tag === 'string')
    && typeof recap.revision === 'number'
    && (recap.state === 'draft' || recap.state === 'shared' || recap.state === 'superseded');
}

class RecapSession {
  private readonly listeners = new Set<() => void>();
  private readonly confirms = new Map<string, ConfirmShare>();
  private snapshot = EMPTY;
  private status: ConversationsRecapStatusResult | null = null;
  private summary: Summary = null;
  private summaryNotice: string | null = null;
  private listRead = 0;
  private statusRead = 0;

  constructor(readonly ports: RecapPorts, readonly conversationId: string) {}

  subscribe = (fn: () => void) => {
    this.listeners.add(fn);
    return () => { this.listeners.delete(fn); };
  };

  getSnapshot = () => this.snapshot;

  private emit(cards = this.snapshot.cards): void {
    this.snapshot = {
      cards,
      summarize: this.ports.status && this.ports.request ? {
        enabled: this.status?.canSummarize === true && this.summary === null && this.summaryNotice === null,
        pending: this.summary?.phase === 'busy',
        unknown: this.summary?.phase === 'unknown',
        notice: this.summaryNotice ?? summarizeReason(this.status?.reason, this.status?.running),
      } : null,
    };
    this.listeners.forEach(fn => fn());
  }

  private patch(id: string, changes: Partial<RecapItemModel>): void {
    const card = this.snapshot.cards.get(id);
    if (card) this.emit(new Map(this.snapshot.cards).set(id, { ...card, ...changes }));
  }

  async readRecaps(): Promise<void> {
    if (!this.ports.list) return;
    const read = ++this.listRead;
    const seen = new Set<string>();
    const incoming: Recap[] = [];
    let cursor: string | null = null;
    try {
      do {
        const page = await this.ports.list({ conversationId: this.conversationId, ...(cursor ? { cursor } : {}) });
        if (read !== this.listRead) return;
        incoming.push(...page.recaps.filter(row => row.conversationId === this.conversationId));
        cursor = page.nextCursor;
        if (cursor && seen.has(cursor)) return;
        if (cursor) seen.add(cursor);
      } while (cursor);
    } catch {
      return;
    }
    const cards = new Map(this.snapshot.cards);
    for (const record of incoming) {
      const card = cards.get(record.recapId);
      if (!card || (record.revision >= card.record.revision
        && !(record.revision === card.record.revision && record.state === 'draft' && card.record.state !== 'draft'))) {
        cards.set(record.recapId, { ...card, record });
      }
    }
    this.emit(cards);
  }

  async readStatus(): Promise<void> {
    if (!this.ports.status || !this.ports.request || this.summary?.phase === 'busy') return;
    const read = ++this.statusRead;
    try {
      const status = await this.ports.status({ conversationId: this.conversationId });
      if (read !== this.statusRead) return;
      this.status = status;
      this.summaryNotice = null;
    } catch {
      if (read !== this.statusRead) return;
      this.status = null;
    }
    this.emit();
  }

  async summarize(confirm: boolean, report: Report): Promise<void> {
    if (!this.ports.request || (!confirm && !this.snapshot.summarize?.enabled)) return;
    if (confirm && this.summary?.phase !== 'unknown') return;
    let key: string;
    try {
      key = this.summary?.key ?? createGroupIdempotencyKey();
    } catch {
      report('总结新消息', { code: 'OPERATION_KEY_UNAVAILABLE' });
      return;
    }
    this.summary = { phase: 'busy', key };
    ++this.statusRead;
    this.emit();
    let refusal: UnavailableDetail | undefined;
    try {
      const result = await this.ports.request({ conversationId: this.conversationId, idempotencyKey: key });
      this.summary = result.operationId === key && (result.state === 'accepted' || result.state === 'running')
        ? null : { phase: 'unknown', key };
      if (!this.summary) {
        this.status = null;
        this.summaryNotice = summarizeReason('running');
        void this.readStatus();
      }
    } catch (error) {
      const method = methodRefusal(error);
      if (!method && error instanceof ClientError && (error.dispatch === 'unknown' || error.code === 'DAEMON_UNAVAILABLE')) {
        this.summary = { phase: 'unknown', key };
      } else if (error instanceof DomainError && error.code === 'RECAP_NOT_READY') {
        this.summary = null;
        this.status = null;
        this.summaryNotice = summarizeReason((error.data as { reason?: unknown } | null)?.reason);
      } else if (method || (error instanceof ClientError && error.dispatch === 'not-dispatched')) {
        this.summary = confirm ? { phase: 'unknown', key } : null;
        refusal = method ?? (error instanceof ClientError ? { code: error.code } : {});
      } else if (error instanceof DomainError) {
        this.summary = null;
        refusal = { code: error.code };
      } else {
        this.summary = { phase: 'unknown', key };
      }
    }
    this.emit();
    if (refusal) report('总结新消息', refusal);
  }

  async addTag(id: string, tag: string, report: Report): Promise<boolean> {
    const card = this.snapshot.cards.get(id);
    if (!this.ports.addTags || !card || card.operation || card.record.state !== 'draft' || !tag.trim()) return false;
    const { record } = card;
    const params = { conversationId: this.conversationId, recapId: id, tags: [tag], expectedRevision: record.revision };
    this.patch(id, { operation: 'tagging', notice: undefined });
    try {
      const { recap } = await this.ports.addTags(params);
      this.acceptRecord(id, recap);
      return true;
    } catch (error) {
      if (error instanceof DomainError) {
        const data = error.data as { recap?: unknown; publishedPostId?: string; supersededBy?: string } | null;
        if (error.code === 'RECAP_REVISION_CONFLICT' && usableRecap(data?.recap, record)) {
          this.acceptRecord(id, data.recap);
          this.patch(id, { notice: '小结已有变化，请核对后再添加。' });
          return false;
        }
        if (error.code === 'RECAP_ALREADY_SHARED') {
          this.acceptRecord(id, { ...record, state: 'shared', publishedPostId: data?.publishedPostId ?? null });
          void this.readRecaps();
          return false;
        }
        if (error.code === 'RECAP_SUPERSEDED') {
          this.superseded(id);
          return false;
        }
      }
      this.patch(id, { operation: undefined });
      const refusal = methodRefusal(error);
      if (refusal) report('添加标签', refusal);
      else {
        this.patch(id, { notice: '标签添加未获确认，请核对小结。' });
        void this.readRecaps();
      }
      return false;
    }
  }

  private acceptRecord(id: string, incoming: Recap): void {
    const current = this.snapshot.cards.get(id)?.record;
    this.patch(id, { operation: undefined,
      ...(current && incoming.revision >= current.revision ? { record: incoming } : {}) });
  }

  private superseded(id: string): void {
    const current = this.snapshot.cards.get(id);
    if (!current) return;
    this.patch(id, { record: { ...current.record, state: 'superseded' }, operation: undefined,
      shareError: undefined, notice: FEED_PUBLISH_COPY.refusals.RECAP_SUPERSEDED });
  }

  clearShareError(id: string): void {
    if (this.snapshot.cards.get(id)?.shareError) this.patch(id, { shareError: undefined });
  }

  async share(id: string, org: string | null, confirm: boolean, input: RecapInput): Promise<'close' | 'stay'> {
    const card = this.snapshot.cards.get(id);
    const publish = this.ports.publish;
    if (!publish || !card) return 'close';
    const retry = this.confirms.get(id);
    if (confirm ? !retry || card.operation !== 'share-unknown' : card.operation || card.record.state !== 'draft') return 'close';
    this.patch(id, { operation: 'sharing', shareError: undefined, notice: undefined });
    const result = await (confirm && retry ? retry() : publish({ conversationId: this.conversationId, recapId: id, ...(org ? { org } : {}) }));
    if (result.status === 'unknown') {
      this.confirms.set(id, result.confirm);
      this.patch(id, { operation: 'share-unknown' });
      return 'close';
    }
    if (confirm && (result.status === 'not-started' || result.status === 'method-refused')) {
      this.patch(id, { operation: 'share-unknown' });
      input.report('分享到动态', { code: result.code ?? undefined,
        ...(result.status === 'method-refused' ? { source: result.source } : {}) });
      return 'close';
    }
    this.confirms.delete(id);
    this.patch(id, { operation: undefined });
    if (result.status === 'accepted') {
      const current = this.snapshot.cards.get(id)?.record ?? card.record;
      const { post } = result;
      if (current.state !== 'superseded') {
        this.acceptRecord(id, { ...current, state: 'shared', publishedPostId: post.postId,
          publishedBy: { id: post.publisher.id, displayName: post.publisher.displayName,
            self: post.publisher.id === input.identity } });
      }
      void this.readRecaps();
      input.toast?.('已分享到动态', { label: '立即查看', onSelect: () => input.viewPost(post.postId) });
    } else if (result.status === 'refused' && result.code === 'ORG_SPACE_NOT_JOINED') {
      if (confirm) this.patch(id, { notice: result.notice });
      else this.patch(id, { shareError: result.notice });
      return confirm ? 'close' : 'stay';
    } else if (result.status === 'refused' && result.code === 'RECAP_SUPERSEDED') {
      this.superseded(id);
    } else {
      input.report('分享到动态', result.status === 'method-refused' ? result : { code: result.code ?? undefined });
    }
    return 'close';
  }
}

interface RecapInput {
  readonly ports?: RecapPorts;
  readonly conversationId: string | null;
  readonly identity?: string;
  readonly messages?: readonly ConversationMessage[];
  readonly report: Report;
  readonly toast?: (message: string, action?: NoticeAction) => void;
  readonly viewPost: (id: string) => void;
}

function sessionFor(ports: RecapPorts, conversationId: string): RecapSession {
  let byId = sessions.get(ports);
  if (!byId) sessions.set(ports, (byId = new Map()));
  const existing = byId.get(conversationId);
  if (existing) return existing;
  const session = new RecapSession(ports, conversationId);
  byId.set(conversationId, session);
  return session;
}

export function useRecapController(input: RecapInput): Snapshot & { readonly actions: RecapActions } {
  const { ports, conversationId, messages, report, viewPost } = input;
  const session = useMemo(() => ports && conversationId ? sessionFor(ports, conversationId) : null, [ports, conversationId]);
  const snapshot = useSyncExternalStore(session?.subscribe ?? noSubscription, session?.getSnapshot ?? emptySnapshot);
  useEffect(() => {
    if (!session || !messages) return;
    void session.readRecaps();
    void session.readStatus();
  }, [session, messages]);
  const declined = session && conversationId?.startsWith('g.') && messages && (!ports?.request || !ports.status);
  return {
    ...snapshot,
    summarize: declined ? { enabled: true, pending: false, unknown: false, notice: null } : snapshot.summarize,
    actions: session ? {
      onSummarize: declined ? () => report('总结新消息', {})
        : ports?.request ? () => { void session.summarize(false, report); } : undefined,
      onDeclined: subject => report(subject, {}),
      onConfirmSummarize: ports?.request ? () => { void session.summarize(true, report); } : undefined,
      onAddTag: ports?.addTags ? (id, tag) => session.addTag(id, tag, report) : undefined,
      onShare: ports?.publish ? (id, org) => session.share(id, org, false, input) : undefined,
      onConfirmShare: ports?.publish ? (id) => { void session.share(id, null, true, input); } : undefined,
      onClearShareError: ports?.publish ? (id) => session.clearShareError(id) : undefined,
      onViewPost: viewPost,
    } : {},
  };
}
