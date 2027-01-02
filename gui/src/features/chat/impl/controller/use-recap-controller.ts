/**
 * Decision record (conversation recap blocks #746, 2026-12-13):
 * - Drives in-place author-only block edits (`conversations.block.edit`) and idempotent publish/unpublish toggles
 *   (`feed.blocks.publish`) over live typed recap blocks read from `conversations.history`.
 * - Connection-local overlays keep immediate accepted state and per-block busy/notice feedback until history
 *   refreshes.
 * - An answered `SUBMIT_OUTCOME_UNKNOWN` (#1550) is an unknown edit, not a refusal: history is read again.
 */
import { useCallback, useMemo, useSyncExternalStore } from 'react';
import { DomainError, methodRefusal } from '../../../../client';
import type { UnavailableDetail } from '../../../../components/notifications';
import type { NoticeAction } from '../../../../state/types';
import type { RecapActions, RecapBlockOverlay } from '../message/recap-model';
import type { RecapPorts } from '../ports';

type Report = (subject: string, detail: UnavailableDetail) => void;

const EMPTY_OVERLAYS: ReadonlyMap<string, RecapBlockOverlay> = new Map();
const sessions = new WeakMap<RecapPorts, Map<string, RecapSession>>();
const noSubscription = () => {};
const emptySnapshot = () => EMPTY_OVERLAYS;

const EDIT_REFUSALS: Readonly<Record<string, string>> = {
  CALLER_NOT_AUTHORIZED: '只有原作者可以编辑这条小结。',
  BLOCK_NOT_FOUND: '这条小结已不存在。',
  CONVERSATION_NOT_FOUND: '这个对话已不存在。',
  CONVERSATION_NOT_MEMBER: '你已不在这个对话里。',
  INVALID_ARGUMENT: '小结正文或标签格式无效。',
};

const PUBLISH_REFUSALS: Readonly<Record<string, string>> = {
  CALLER_NOT_AUTHORIZED: '你没有该对话的动态发布权限。',
  BLOCK_NOT_PUBLISHABLE: '该消息块不能发布到动态。',
  BLOCK_NOT_FOUND: '这条小结已不存在。',
  CONVERSATION_NOT_FOUND: '这个对话已不存在。',
  CONVERSATION_NOT_MEMBER: '你已不在这个对话里。',
  INVALID_ARGUMENT: '发布参数无效。',
};

interface PublicationView {
  readonly identity?: string;
  readonly generation?: string;
  readonly rereadGroup?: (conversationId: string) => Promise<void> | undefined;
  readonly onMutated?: () => void | Promise<void>;
}

class RecapSession {
  private readonly listeners = new Map<() => void, PublicationView>();
  private visit = 0;
  private overlays: ReadonlyMap<string, RecapBlockOverlay> = EMPTY_OVERLAYS;

  constructor(readonly ports: RecapPorts, readonly conversationId: string) {}

  subscribe(fn: () => void, view: PublicationView) {
    this.listeners.set(fn, view);
    return () => {
      this.listeners.delete(fn);
      if (this.listeners.size > 0) return;
      this.visit++;
      const retained = new Map<string, RecapBlockOverlay>();
      for (const [id, state] of this.overlays) {
        const { operation, notice, text, tags, editedAtMs } = state;
        if (operation || notice || text !== undefined) retained.set(id, { operation, notice, text, tags, editedAtMs });
      }
      this.overlays = retained;
    };
  }

  getSnapshot = () => this.overlays;

  private patch(blockId: string, changes: Partial<RecapBlockOverlay>): void {
    const next = new Map(this.overlays);
    const current = next.get(blockId) ?? {};
    next.set(blockId, { ...current, ...changes });
    this.overlays = next;
    this.listeners.forEach((_, fn) => fn());
  }

  async editBlock(
    blockId: string,
    update: { readonly message: string; readonly tags: readonly string[]; readonly expectedEditedAtMs?: number | null },
    report: Report,
    onMutated?: () => void,
  ): Promise<boolean> {
    if (!this.ports.editBlock || this.overlays.get(blockId)?.operation) return false;
    this.patch(blockId, { operation: 'editing', notice: undefined });
    try {
      const result = await this.ports.editBlock({
        conversationId: this.conversationId,
        blockId,
        message: update.message,
        tags: update.tags,
        ...(update.expectedEditedAtMs === undefined ? {} : { expectedEditedAtMs: update.expectedEditedAtMs }),
      });
      this.patch(blockId, {
        operation: undefined,
        notice: undefined,
        text: result.message,
        tags: result.tags ?? update.tags,
        editedAtMs: result.editedAtMs,
      });
      onMutated?.();
      return true;
    } catch (error) {
      this.patch(blockId, { operation: undefined });
      const refusal = methodRefusal(error);
      if (refusal) {
        report('编辑小结', refusal);
        return false;
      }
      if (error instanceof DomainError && error.code !== 'SUBMIT_OUTCOME_UNKNOWN') {
        this.patch(blockId, { notice: EDIT_REFUSALS[error.code] ?? '编辑未完成，请稍后重试。' });
        return false;
      }
      this.patch(blockId, { notice: '编辑结果未知，请核对最新内容。' });
      onMutated?.();
      return false;
    }
  }

  async setPublished(
    blockId: string,
    published: boolean,
    input: RecapInput,
    confirmation?: { readonly message: string; readonly tags: readonly string[]; readonly editedAtMs: number | null; readonly publishedAtMs?: number | null; readonly publishedVersionMs?: number | null },
  ): Promise<void> {
    if (!this.ports.setPublished || this.overlays.get(blockId)?.operation) return;
    const visit = this.visit;
    const expectedPublishedVersionMs = confirmation?.publishedVersionMs ?? null;
    const subject = published ? '发布到动态' : '下架动态';
    this.patch(blockId, { operation: published ? 'publishing' : 'unpublishing', notice: undefined });
    const outcome = await this.ports.setPublished({
      conversationId: this.conversationId,
      blockId,
      published,
      ...(confirmation ? {
        expectedPublishedAtMs: confirmation.publishedAtMs,
        expectedPublishedVersionMs: confirmation.publishedVersionMs,
        ...(published ? {
          expectedMessage: confirmation.message,
          expectedTags: confirmation.tags,
          expectedEditedAtMs: confirmation.editedAtMs,
        } : {}),
      } : {}),
    });
    if (visit !== this.visit) {
      try {
        if (outcome.status === 'unknown' || (outcome.status === 'accepted'
          && outcome.value.conversationId === this.conversationId && outcome.value.blockId === blockId
          && outcome.value.published === published)) {
          const current = [...this.listeners.values()].find(view =>
            view.identity === input.identity && view.generation === input.generation);
          if (current?.rereadGroup) await current.rereadGroup(this.conversationId);
          else await current?.onMutated?.();
        }
      } finally {
        this.patch(blockId, { operation: undefined });
      }
      return;
    }
    if (outcome.status === 'accepted') {
      const value = outcome.value;
      const current = this.overlays.get(blockId);
      const responseVersion = value.publishedVersionMs ?? null;
      const currentVersion = current?.publishedVersionMs ?? null;
      const stale = (expectedPublishedVersionMs !== null
        && (responseVersion === null || responseVersion < expectedPublishedVersionMs))
        || (currentVersion !== null && (responseVersion === null || responseVersion < currentVersion));
      if (stale) {
        this.patch(blockId, { operation: undefined });
        input.onMutated?.();
        return;
      }
      const publishedBy = value.publishedBy?.id ?? null;
      const publishedByLabel = value.publishedBy && value.publishedBy.id !== input.identity
        ? value.publishedBy.displayName
        : null;
      this.patch(blockId, {
        operation: undefined,
        notice: undefined,
        published: value.published,
        publishedBy,
        publishedByLabel,
        publishedAtMs: value.publishedAtMs,
        publishedVersionMs: value.publishedVersionMs,
      });
      input.onMutated?.();
      if (value.published) {
        input.toast?.('已发布到动态', { label: '立即查看', onSelect: () => input.viewBlock(blockId) });
      } else {
        input.toast?.('已从动态下架');
      }
      return;
    }
    this.patch(blockId, { operation: undefined });
    if (outcome.status === 'method-refused') {
      input.report(subject, { source: outcome.source, code: outcome.code });
      return;
    }
    if (outcome.status === 'refused') {
      this.patch(blockId, { notice: PUBLISH_REFUSALS[outcome.code] ?? `${subject}被拒绝。` });
      return;
    }
    this.patch(blockId, { notice: '操作结果未知，请刷新核对最新状态。' });
    input.onMutated?.();
  }
}

interface RecapInput extends PublicationView {
  readonly ports?: RecapPorts;
  readonly conversationId: string | null;
  readonly report: Report;
  readonly toast?: (message: string, action?: NoticeAction) => void;
  readonly viewBlock: (blockId: string) => void;
  readonly onMutated?: () => void | Promise<void>;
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

export function useRecapController(input: RecapInput): {
  readonly overlays: ReadonlyMap<string, RecapBlockOverlay>;
  readonly actions: RecapActions;
} {
  const { ports, conversationId, report, viewBlock, onMutated } = input;
  const session = useMemo(() => (ports && conversationId ? sessionFor(ports, conversationId) : null), [ports, conversationId]);
  const { identity, generation, rereadGroup } = input;
  const subscribe = useCallback((fn: () => void) => (
    session?.subscribe(fn, { identity, generation, rereadGroup, onMutated }) ?? noSubscription
  ), [session, identity, generation, rereadGroup, onMutated]);
  const overlays = useSyncExternalStore(subscribe, session?.getSnapshot ?? emptySnapshot);
  return {
    overlays,
    actions: session ? {
      onEditRecap: ports?.editBlock ? (blockId, update) => session.editBlock(blockId, update, report, onMutated) : undefined,
      onPublishRecap: ports?.setPublished ? (blockId, confirmation) => {
        void session.setPublished(blockId, true, input, confirmation);
      } : undefined,
      onUnpublishRecap: ports?.setPublished ? (blockId, confirmation) => {
        void session.setPublished(blockId, false, input, confirmation);
      } : undefined,
      onViewFeedBlock: viewBlock,
    } : {},
  };
}
