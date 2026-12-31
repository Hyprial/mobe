/**
 * Decision record (group chat send controller, slice GC5-2, 2026-11-21):
 * - Owns per-group draft text, reply target, send lifecycle (`in-flight` /
 *   `success` / `definitive-failure` / `unknown`), and optimistic local sent
 *   entries outside `connected-chat.ts`.
 * - Each `send()` call issues at most one `conversations.post` port call and
 *   never auto-resends on `unknown` or touches the 1:1 `sessionStorage` key.
 * - Local `delivery: 'sent'` messages render immediately after acceptance and
 *   are superseded by authoritative history entries with the same `messageId`
 *   via `mergeGroupDisplayedMessages` / `reconcileMessages`.
 * - Editing the draft clears `definitive-failure` / `not-sent` / `success` so
 *   the user can revise and resend, while `unknown` stays visible until the
 *   user explicitly dismisses it.
 * - Slice GC5-4 (2026-11-21): tracks per-group selected `mentions` (member ids),
 *   pre-selects an agent author when replying to an agent message (never on own
 *   messages or membership events), sends non-empty `mentions` in
 *   `conversations.post`, and clears selected `mentions` on acceptance.
 */

import { useMemo } from 'react';
import type { UnavailableDetail } from '../../../../components/notifications';
import type { ConversationMessage } from '../../../../state/gui-view-model';
import type { OperationStatus } from '../../../../state/operation-lifecycle';
import type { TabDrafts } from '../tab-drafts';
import { clearAcceptedDraft, type ComposerDrafts, type RecapDraft } from '../composer-draft';
import { isGroupPostMethodRefused, type GroupPostApi } from '../daemon-api/group-post';
import { pendingMessage } from '../pending-message';

export interface GroupReplyTarget {
  readonly messageId: string;
  readonly authorName: string;
  readonly excerpt: string;
}

export interface GroupSendPort {
  readonly draftStore?: TabDrafts;
  readonly post: GroupPostApi;
  readonly reportUnavailable?: (subject: string, detail: UnavailableDetail) => void;
  readonly identity?: string;
  readonly resolveMemberName?: (groupId: string, memberId: string) => string;
}

export interface GroupSendOperation {
  readonly targetId: string;
  readonly requestId: string;
  readonly status: OperationStatus;
  readonly canRetry: false;
  readonly error?: string;
}

export interface GroupSendSnapshot extends ComposerDrafts {
  readonly replyTargets: Readonly<Record<string, GroupReplyTarget | undefined>>;
  readonly mentions: Readonly<Record<string, readonly string[]>>;
  readonly operations: Readonly<Record<string, GroupSendOperation | undefined>>;
  readonly sentMessages: Readonly<Record<string, readonly ConversationMessage[]>>;
  readonly pendingMessages: Readonly<Record<string, ConversationMessage | undefined>>;
}

export const EMPTY_GROUP_SEND_SNAPSHOT: GroupSendSnapshot = {
  drafts: {}, recapDrafts: {},
  replyTargets: {},
  mentions: {},
  operations: {},
  sentMessages: {}, pendingMessages: {},
};

function replyExcerptOf(text: string): string {
  return text.trim().replace(/\s+/g, ' ').slice(0, 120);
}

/** Merges authoritative group history with locally accepted sends by message id. */
export function mergeGroupDisplayedMessages(
  historyMessages: readonly ConversationMessage[],
  localSent: readonly ConversationMessage[] | undefined,
): readonly ConversationMessage[] {
  if (!localSent || localSent.length === 0) return historyMessages;
  const historyIds = new Set(historyMessages.map(message => message.id));
  const pending = localSent.filter(message => !historyIds.has(message.id));
  if (pending.length === 0) return historyMessages;
  return [...historyMessages, ...pending];
}

function endsMention(text: string, end: number): boolean {
  return !/[A-Za-z0-9_-]/.test(text[end] ?? '') && !/^\.[A-Za-z0-9_-]/.test(text.slice(end, end + 2));
}

export function hasMentionToken(draft: string, token: string): boolean {
  if (!token) return false;
  for (let i = draft.indexOf(token); i >= 0; i = draft.indexOf(token, i + token.length)) {
    if (endsMention(draft, i + token.length)) return true;
  }
  return false;
}

interface ReplyMention {
  id: string;
  token: string;
  start: number | null;
  space: number | null;
  manual: number[];
}

function moveMentions(
  mention: ReplyMention, before: string, after: string, caret = after.length, replaced?: readonly [number, number],
): void {
  const delta = after.length - before.length;
  const prefixLimit = Math.min(replaced?.[0] ?? before.length, Math.max(0, caret - Math.max(0, delta)));
  let left = 0;
  while (left < prefixLimit && left < before.length && before[left] === after[left]) left++;
  let right = before.length;
  const suffixLimit = Math.max(left, replaced?.[1] ?? 0);
  while (right > suffixLimit && right + delta > left && before[right - 1] === after[right + delta - 1]) right--;
  const move = (start: number, size: number) => start + size <= left ? start : start >= right ? start + delta : null;
  const size = mention.token.length;
  if (mention.start !== null) {
    mention.start = move(mention.start, size);
    if (mention.space !== null) mention.space = move(mention.space, 1);
  }
  mention.manual = mention.manual.map(start => move(start, size))
    .filter((start): start is number => start !== null);
}

export class GroupSendController {
  private snapshot: GroupSendSnapshot = EMPTY_GROUP_SEND_SNAPSHOT;
  private listeners = new Set<() => void>();
  private readonly automaticMentions = new WeakMap<GroupReplyTarget, ReplyMention>();

  constructor(private readonly port: GroupSendPort) {
    port.draftStore?.onGroupResume(group => this.restore(group));
    port.draftStore?.onDiscard(address => {
      if (!address) this.update(EMPTY_GROUP_SEND_SNAPSHOT);
      else if (address[0] === 'group') this.discardDraft(address[1]);
    });
  }

  discardDraft(groupId: string): void {
    const drafts = { ...this.snapshot.drafts };
    const recapDrafts = { ...this.snapshot.recapDrafts };
    delete drafts[groupId];
    delete recapDrafts[groupId];
    this.update({ drafts, recapDrafts });
    this.clearTransient(groupId);
  }

  restore(groupId: string): void {
    if (this.snapshot.drafts[groupId] !== undefined || this.snapshot.recapDrafts[groupId]) return;
    const record = this.port.draftStore?.read(['group', groupId]);
    if (record) this.update({
      drafts: { ...this.snapshot.drafts, [groupId]: record.text },
      recapDrafts: { ...this.snapshot.recapDrafts, [groupId]: record.recap },
    });
  }

  getSnapshot = (): GroupSendSnapshot => this.snapshot;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  private update(change: Partial<GroupSendSnapshot>): void {
    this.snapshot = { ...this.snapshot, ...change };
    this.listeners.forEach(listener => listener());
  }

  setRecapDraft = (groupId: string, value: RecapDraft): void => {
    this.port.draftStore?.save(['group', groupId], this.snapshot.drafts[groupId] ?? '', value);
    this.update({ recapDrafts: { ...this.snapshot.recapDrafts, [groupId]: value } });
  };

  setDraft = (groupId: string, value: string, caret?: number, replaced?: readonly [number, number]): void => {
    const target = this.snapshot.replyTargets[groupId];
    const auto = target && this.automaticMentions.get(target);
    if (auto) moveMentions(auto, this.snapshot.drafts[groupId] ?? '', value, caret, replaced);
    this.port.draftStore?.save(['group', groupId], value, this.snapshot.recapDrafts[groupId]);
    const currentOp = this.snapshot.operations[groupId];
    const clearsOperation = currentOp !== undefined
      && (currentOp.status === 'definitive-failure' || currentOp.status === 'not-sent' || currentOp.status === 'success');
    this.update({
      drafts: { ...this.snapshot.drafts, [groupId]: value },
      ...(clearsOperation ? { operations: { ...this.snapshot.operations, [groupId]: undefined } } : {}),
    });
  };

  setReplyTarget(groupId: string, message: ConversationMessage): void {
    if (!groupId || message.membershipEvent || message.author === 'system'
      || (message.delivery !== undefined && message.delivery !== 'sent')) return;
    this.clearReplyTarget(groupId);
    const authorName = message.author === 'user' ? '你' : (message.authorName ?? message.targetId);
    const excerpt = message.bodyNotRecorded ? '正文未记录' : replyExcerptOf(message.text);
    const target = { messageId: message.id, authorName, excerpt };
    const replyMentionId = message.author === 'assistant'
      && message.authorId
      && message.authorId !== this.port.identity
      && !message.authorId.startsWith('user:')
      ? message.authorId
      : undefined;
    const currentMentions = this.snapshot.mentions[groupId] ?? [];
    const added = replyMentionId && !currentMentions.includes(replyMentionId) ? replyMentionId : undefined;
    if (added) {
      const draft = this.snapshot.drafts[groupId] ?? '';
      const token = `@${this.port.resolveMemberName?.(groupId, added) ?? added}`;
      const insert = !hasMentionToken(draft, token);
      this.automaticMentions.set(target, { id: added, token, start: insert ? 0 : null, space: insert ? token.length : null, manual: [] });
      if (insert) this.setDraft(groupId, `${token} ${draft}`);
    }
    this.update({
      replyTargets: {
        ...this.snapshot.replyTargets,
        [groupId]: target,
      },
      ...(added
        ? { mentions: { ...this.snapshot.mentions, [groupId]: [...currentMentions, added] } }
        : {}),
    });
  }

  selectMention(groupId: string, memberId: string, start: number): void {
    const target = this.snapshot.replyTargets[groupId];
    const auto = target && this.automaticMentions.get(target);
    if (auto?.start === start) auto.start = null;
    if (auto) {
      auto.manual = auto.manual.filter(offset => offset !== start);
      if (auto.id === memberId) auto.manual.push(start);
    }
    if (!this.snapshot.mentions[groupId]?.includes(memberId)) this.toggleMention(groupId, memberId);
  }

  toggleMention(groupId: string, memberId: string): void {
    if (!groupId || !memberId) return;
    const current = this.snapshot.mentions[groupId] ?? [];
    if (current.includes(memberId)) return this.removeMention(groupId, memberId);
    this.update({
      mentions: { ...this.snapshot.mentions, [groupId]: [...current, memberId] },
    });
  }

  removeMention(groupId: string, memberId: string, source: 'edit' | 'selection' = 'selection'): void {
    if (!groupId || !memberId) return;
    const current = this.snapshot.mentions[groupId] ?? [];
    if (!current.includes(memberId)) return;
    const target = this.snapshot.replyTargets[groupId];
    if (source === 'selection' && target && this.automaticMentions.get(target)?.id === memberId) {
      this.automaticMentions.delete(target);
    }
    this.update({
      mentions: { ...this.snapshot.mentions, [groupId]: current.filter(id => id !== memberId) },
    });
  }

  pruneMentions(groupId: string, validMemberIds: ReadonlySet<string>): void {
    const current = this.snapshot.mentions[groupId] ?? [];
    if (current.length === 0) return;
    const next = current.filter(id => validMemberIds.has(id));
    if (next.length === current.length) return;
    this.update({
      mentions: { ...this.snapshot.mentions, [groupId]: next },
    });
  }

  clearReplyTarget(groupId: string): void {
    const target = this.snapshot.replyTargets[groupId];
    if (!target) return;
    const automatic = this.automaticMentions.get(target);
    if (automatic) {
      const draft = this.snapshot.drafts[groupId] ?? '';
      const { token, start, id, manual, space } = automatic;
      this.automaticMentions.delete(target);
      const intact = (offset: number) => draft.startsWith(token, offset) && endsMention(draft, offset + token.length);
      if (start !== null && intact(start)) {
        const end = start + token.length;
        const rest = space !== null && space >= end && !draft.slice(end, space).trim()
          ? draft.slice(end, space) + draft.slice(space + 1) : draft.slice(end);
        this.setDraft(groupId, draft.slice(0, start) + rest);
      }
      if (!manual.some(intact)) this.removeMention(groupId, id);
    }
    this.update({
      replyTargets: { ...this.snapshot.replyTargets, [groupId]: undefined },
    });
  }

  dismissUnknown(groupId: string): void {
    if (this.snapshot.operations[groupId]?.status !== 'unknown') return;
    this.update({
      operations: { ...this.snapshot.operations, [groupId]: undefined },
      pendingMessages: { ...this.snapshot.pendingMessages, [groupId]: undefined },
    });
  }

  clearTransient(groupId: string): void {
    this.update({
      operations: { ...this.snapshot.operations, [groupId]: undefined },
      pendingMessages: { ...this.snapshot.pendingMessages, [groupId]: undefined },
      sentMessages: { ...this.snapshot.sentMessages, [groupId]: [] },
      replyTargets: { ...this.snapshot.replyTargets, [groupId]: undefined },
      mentions: { ...this.snapshot.mentions, [groupId]: [] },
    });
  }

  reconcileMessages(groupId: string, historyMessages: readonly ConversationMessage[]): void {
    const local = this.snapshot.sentMessages[groupId];
    if (!local || local.length === 0) return;
    const historyIds = new Set(historyMessages.map(message => message.id));
    const remaining = local.filter(message => !historyIds.has(message.id));
    if (remaining.length === local.length) return;
    this.update({
      sentMessages: { ...this.snapshot.sentMessages, [groupId]: remaining },
    });
  }

  async send(
    groupId: string,
    text: string,
    options?: { readonly kind?: 'message' | 'recap'; readonly tags?: readonly string[] },
  ): Promise<void> {
    if (!this.port.identity || !groupId || text.trim().length === 0) return;
    const current = this.snapshot.operations[groupId];
    if (current?.status === 'in-flight' || current?.status === 'unknown') return;
    const pending = pendingMessage(groupId, this.port.identity, text);
    const replyTarget = this.snapshot.replyTargets[groupId];
    const mentions = this.snapshot.mentions[groupId] ?? [];
    const submitted = this.snapshot;
    const kind = options?.kind;
    const tags = options?.tags && options.tags.length > 0 ? [...options.tags] : undefined;
    this.update({
      pendingMessages: { ...this.snapshot.pendingMessages, [groupId]: pending },
      operations: {
        ...this.snapshot.operations,
        [groupId]: { targetId: groupId, requestId: pending.id, status: 'in-flight', canRetry: false },
      },
    });
    const settleDraft = this.port.draftStore?.sending(['group', groupId]);
    const outcome = await this.port.post.post({
      conversationId: groupId,
      message: text,
      ...(replyTarget ? { replyTo: replyTarget.messageId } : {}),
      ...(mentions.length > 0 ? { mentions: [...mentions] } : {}),
      ...(kind ? { kind } : {}),
      ...(tags ? { tags } : {}),
    });
    settleDraft?.(outcome.status);
    if (this.snapshot.pendingMessages[groupId]?.id !== pending.id) return;
    const pendingMessages = { ...this.snapshot.pendingMessages, [groupId]: outcome.status === 'unknown'
      ? { ...pending, delivery: 'unknown' as const } : undefined };
    if (outcome.status === 'accepted') {
      const mentionNames = mentions.map(id => (this.port.resolveMemberName
        ? this.port.resolveMemberName(groupId, id)
        : id));
      const localMessage: ConversationMessage = {
        ...pending, id: outcome.messageId, delivery: 'sent',
        ...(kind === 'recap' ? { blockKind: 'recap' as const } : {}),
        ...(tags ? { tags } : {}),
        ...(replyTarget ? {
          replyTo: {
            messageId: replyTarget.messageId,
            authorName: replyTarget.authorName,
            excerpt: replyTarget.excerpt,
          },
        } : {}),
        ...(mentionNames.length > 0 ? { mentions: mentionNames } : {}),
      };
      const existing = this.snapshot.sentMessages[groupId] ?? [];
      const nextSent = [...existing.filter(item => item.id !== outcome.messageId), localMessage];
      this.update({
        ...clearAcceptedDraft(this.snapshot, submitted, groupId),
        pendingMessages,
        ...(this.snapshot.replyTargets[groupId] === replyTarget
          ? { replyTargets: { ...this.snapshot.replyTargets, [groupId]: undefined } } : {}),
        ...(this.snapshot.mentions[groupId] === submitted.mentions[groupId]
          ? { mentions: { ...this.snapshot.mentions, [groupId]: [] } } : {}),
        operations: {
          ...this.snapshot.operations,
          [groupId]: { targetId: groupId, requestId: outcome.operationKey, status: 'success', canRetry: false },
        },
        sentMessages: { ...this.snapshot.sentMessages, [groupId]: nextSent },
      });
      return;
    }
    if (isGroupPostMethodRefused(outcome)) {
      this.update({
        pendingMessages,
        operations: {
          ...this.snapshot.operations,
          [groupId]: { targetId: groupId, requestId: '', status: 'not-sent', canRetry: false },
        },
      });
      this.port.reportUnavailable?.('发送消息', { code: outcome.code, source: outcome.source });
      return;
    }
    if (outcome.status === 'refused') {
      this.update({
        pendingMessages,
        operations: {
          ...this.snapshot.operations,
          [groupId]: {
            targetId: groupId,
            requestId: outcome.operationKey,
            status: 'definitive-failure',
            canRetry: false,
            error: outcome.notice,
          },
        },
      });
      return;
    }
    if (outcome.status === 'unknown') {
      this.update({
        pendingMessages,
        operations: {
          ...this.snapshot.operations,
          [groupId]: {
            targetId: groupId,
            requestId: outcome.operationKey,
            status: 'unknown',
            canRetry: false,
            error: outcome.notice,
          },
        },
      });
      return;
    }
    this.update({
      pendingMessages,
      operations: {
        ...this.snapshot.operations,
        [groupId]: {
          targetId: groupId,
          requestId: '',
          status: outcome.reason === 'capability-unavailable' || outcome.reason === 'key-generation-failed'
            ? 'definitive-failure' : 'not-sent',
          canRetry: false,
          error: outcome.notice,
        },
      },
    });
  }
}

/** Builds one group send controller per injected capability generation. */
export function useGroupSend(port: GroupSendPort | undefined): GroupSendController | null {
  return useMemo(() => (port ? new GroupSendController(port) : null), [port]);
}
