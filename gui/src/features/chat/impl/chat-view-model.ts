/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §1.3, §1.5, §2.3, layer A):
 * - `ChatViewModel` is all the chat view reads. It is built from the controller snapshots by pure functions, so
 *   the Contract Mock entry and the daemon entry render the same structure from different data.
 * - Status: `landing` when no conversation is open and the route names none (the phone shows the recent list, the desktop a hint),
 *   `loading` until the first read (or while a named conversation
 *   is being opened), `error` when the first read fails or the named conversation cannot be found, `empty` for a conversation without
 *   messages (a new one included), `ready` otherwise. A later read that fails keeps the rows and adds
 *   `staleNotice` in place rather than replacing the stream with an error.
 * - Empty pages with an incomplete read or an older cursor retain the history notice or pagination control.
 * - The composer is `ready` or `readonly`. A group the reader is not in, or a conversation without the send port,
 *   is read-only and draws no input; a refusal at send time is the controller's notice, not a closed composer.
 * - The operation of the open conversation becomes one line under the stream (`outgoing`): pending, failed with
 *   the wire copy, or unknown. A tab-local recovery key is a separate line whose only actions are the key lookup
 *   and dropping the key; neither ever resends.
 * - Recaps overlay the history anchor, and summarize draws only when the session serves both status and request.
 * - (layer B, P1-plan §1.7, §1.8, §1.8a) A group the reader can post to has mention candidates (null elsewhere, so
 *   a direct chat has no list), the selected mentions and the quoted message. `focusMessageId` is the message the
 *   stream should find and highlight; the stream pages back to find it and says so in place when it cannot.
 * - (layer G) `composer.blocked` mirrors the send controllers' guards: any send in flight, and a group post whose
 *   result is unknown until it is dismissed. A direct chat may send again after an unknown result; its old key is
 *   settled by lookup, never by a resend.
 */
import type { PublicationModel } from './publication/use-publication';
import type { RecheckMessage } from './message/recheck-message';
import type { RecapDraft } from '../../chat-channels';
import type { AvatarSubject } from '../../../components/avatar';
import type { ConversationMessage } from '../../../state/gui-view-model';
import type { OperationStatus } from '../../../state/operation-lifecycle';
import type { ObjectPanelSubject } from '../../../state/routes';
import type { MentionCandidatesModel } from './composer/mention-model';
import { chatItems, type ChatItem, type QuoteModel } from './message/message-view-model';
import type { RecapActions, RecapBlockOverlay } from './message/recap-model';

export type ChatStatus = 'landing' | 'loading' | 'ready' | 'empty' | 'error';

export interface ChatSubjectModel {
  readonly kind: 'direct' | 'group';
  readonly id: string;
  readonly title: string;
  /** The raw address, only when the conversation has no name; drawn under 「高级」 and nowhere else (#1487). */
  readonly address?: string;
  readonly avatar: AvatarSubject;
  readonly panel: ObjectPanelSubject | null;
}

export type ChatMembership = 'member' | 'not-member' | 'not-found' | 'removed' | null;

export interface ChatComposerModel {
  readonly placeholder: string;
  readonly draft: string;
  readonly recapDraft?: RecapDraft;
  readonly capability: 'ready' | 'readonly';
  /** Why a read-only conversation cannot be written to, when the controller knows. */
  readonly readonlyReason?: string | null;
  readonly sending: boolean;
  readonly blocked: boolean;
  readonly quote: QuoteModel | null;
  readonly mentions: readonly { readonly id: string; readonly label: string }[];
  readonly mentionCandidates: MentionCandidatesModel | null;
}

export type OutgoingModel =
  | { readonly status: 'pending' }
  | { readonly status: 'failed'; readonly error?: string }
  | { readonly status: 'unknown'; readonly error?: string };

export interface ChatViewModel {
  readonly status: ChatStatus;
  readonly error: string | null;
  readonly staleNotice: string | null;
  readonly notice: string | null;
  readonly historyInterrupted?: boolean;
  readonly subject: ChatSubjectModel | null;
  readonly items: readonly ChatItem[];
  readonly history: { readonly canLoadOlder: boolean; readonly loadingOlder: boolean; readonly notice: string | null };
  readonly composer: ChatComposerModel;
  readonly membership: ChatMembership;
  readonly outgoing: OutgoingModel | null;
  readonly recovery: { readonly notice: string } | null;
  readonly focusMessageId: string | null;
  readonly suggestions: readonly string[];
}

export interface ComposerSendOptions {
  readonly kind?: 'message' | 'recap';
  readonly tags?: readonly string[];
}

export interface ChatTabs {
  readonly items: readonly { id: string; label: string; title?: string }[];
  readonly selected: string;
  readonly select: (id: string) => void;
  readonly add?: () => void;
  readonly create?: (title: string) => Promise<boolean>;
  readonly error?: string;
  readonly retry?: () => void;
  readonly blocked?: boolean;
}

export interface ChatActions extends RecapActions {
  readonly publication?: PublicationModel;
  readonly tabs?: ChatTabs;
  readonly messageScope?: string;
  readonly onRecheck?: RecheckMessage;
  readonly assistantOwner?: string;
  readonly onCreateAssistant?: (task: 'todo' | 'packing') => void;
  readonly onSend?: (draft: string, options?: ComposerSendOptions) => void;
  readonly onDraftChange: (draft: string, caret?: number, replaced?: readonly [number, number]) => void;
  readonly onRecapDraftChange?: (draft: RecapDraft) => void;
  readonly onLoadOlder?: () => void;
  readonly latestReadableId?: string;
  readonly onLatestVisible?: () => void;
  readonly onRetryRead?: () => void;
  /** The organisation's contacts, offered to a reader who was removed from the group. */
  readonly onOpenContacts?: () => void;
  readonly onRefreshHistory?: () => void;
  readonly onLookupUnknown?: () => void;
  readonly onAbandonUnknown?: () => void;
  readonly onDismissUnknown?: () => void;
  readonly onQuote?: (messageId: string) => void;
  readonly onCancelQuote?: () => void;
  readonly onMentionsNeeded?: () => void;
  readonly onMention?: (memberId: string, start: number) => void;
  readonly onOpenPanel?: () => void;
  readonly onNewGroup?: () => void;
  readonly onOpenReference: (ref: string) => void;
}

export interface ChatHistoryInput {
  readonly status: 'loading' | 'ready' | 'error' | 'new' | 'unread' | 'unconfirmed';
  readonly error?: string;
  readonly stale?: boolean;
  readonly messages: readonly ConversationMessage[];
  readonly canLoadOlder?: boolean;
  readonly loadingOlder?: boolean;
  readonly notice?: string;
}

export interface ChatModelInput {
  readonly subject: ChatSubjectModel | null;
  readonly now: number;
  /** The route names a conversation the controllers have not opened yet. */
  readonly opening?: boolean;
  /** Why the conversation the route names cannot be opened. */
  readonly openError?: string | null;
  readonly history?: ChatHistoryInput;
  readonly historyInterrupted?: boolean;
  readonly composer?: 'ready' | 'readonly';
  readonly readonlyReason?: string | null;
  readonly draft?: string;
  readonly recapDraft?: RecapDraft;
  readonly membership?: ChatMembership;
  readonly operation?: { readonly status: OperationStatus; readonly error?: string };
  readonly recovery?: { readonly notice: string } | null;
  readonly notice?: string | null;
  readonly quote?: QuoteModel | null;
  readonly mentions?: readonly { readonly id: string; readonly label: string }[];
  readonly mentionCandidates?: MentionCandidatesModel | null;
  readonly focusMessageId?: string | null;
  readonly selfId?: string;
  readonly canPublishRecap?: boolean;
  readonly isOwner?: boolean;
  readonly resolveName?: (principalId: string) => string;
  readonly recapOverlays?: ReadonlyMap<string, RecapBlockOverlay>;
}

const DIRECT_STARTERS = ['帮我整理今天的待办', '解释一个技术概念', '给这段文字润色'] as const;

function placeholderOf(subject: ChatSubjectModel | null): string {
  if (!subject) return '发消息';
  return subject.kind === 'group' ? `给 ${subject.title} 发消息，@ 提及成员` : `给 ${subject.title} 发消息`;
}

function outgoingOf(operation: ChatModelInput['operation']): OutgoingModel | null {
  if (!operation) return null;
  switch (operation.status) {
    case 'in-flight': return { status: 'pending' };
    case 'definitive-failure': return operation.error ? { status: 'failed', error: operation.error } : { status: 'failed' };
    case 'unknown': return operation.error ? { status: 'unknown', error: operation.error } : { status: 'unknown' };
    default: return null;
  }
}

function statusOf(input: ChatModelInput): { status: ChatStatus; error: string | null; staleNotice: string | null } {
  const history = input.history;
  if (!input.subject) {
    if (input.openError) return { status: 'error', error: input.openError, staleNotice: null };
    return { status: input.opening ? 'loading' : 'landing', error: null, staleNotice: null };
  }
  const hasRows = Boolean(history?.messages.length);
  if (!history || (history.status === 'loading' && !hasRows)) return { status: 'loading', error: null, staleNotice: null };
  if (history.status === 'error') {
    return hasRows
      ? { status: 'ready', error: null, staleNotice: history.error ?? '最新消息暂时读不到。' }
      : { status: 'error', error: history.error ?? '对话暂时读不到。', staleNotice: null };
  }
  const staleNotice = history.stale ? history.error ?? '最新消息暂时读不到。' : null;
  const incomplete = history.notice !== undefined || history.canLoadOlder
    || history.status === 'unread' || history.status === 'unconfirmed';
  return { status: hasRows || incomplete ? 'ready' : 'empty', error: null, staleNotice };
}

/** The chat view model from one conversation's controller state; pure. */
export function chatViewModel(input: ChatModelInput): ChatViewModel {
  const { subject, history } = input;
  const membership = input.membership ?? null;
  const closed = membership !== null && membership !== 'member';
  const capability = !subject || closed || input.composer !== 'ready' ? 'readonly' : 'ready';
  const outgoing = outgoingOf(input.operation);
  return {
    ...statusOf(input),
    notice: input.notice ?? null,
    historyInterrupted: input.historyInterrupted,
    subject,
    items: subject && history
      ? chatItems(history.messages, {
        kind: subject.kind,
        now: input.now,
        peerName: subject.title,
        selfId: input.selfId,
        canPublishRecap: !closed && input.canPublishRecap === true,
        isOwner: !closed && input.isOwner === true,
        resolveName: input.resolveName,
        recapOverlays: input.recapOverlays,
      })
      : [],
    history: {
      canLoadOlder: history?.canLoadOlder === true,
      loadingOlder: history?.loadingOlder === true,
      notice: history?.notice ?? (history?.status === 'unread' || history?.status === 'unconfirmed'
        ? '对话历史尚未确认。' : null),
    },
    composer: {
      placeholder: placeholderOf(subject),
      draft: input.draft ?? '',
      recapDraft: input.recapDraft,
      capability,
      readonlyReason: capability === 'readonly' ? input.readonlyReason ?? null : null,
      sending: outgoing?.status === 'pending',
      blocked: input.recovery != null || outgoing?.status === 'pending' || (subject?.kind === 'group' && outgoing?.status === 'unknown'),
      quote: input.quote ?? null,
      mentions: input.mentions ?? [],
      mentionCandidates: capability === 'ready' && subject?.kind === 'group' ? input.mentionCandidates ?? null : null,
    },
    membership,
    outgoing: outgoing?.status === 'pending' && history?.messages.some(row => row.delivery === 'pending') ? null : outgoing,
    recovery: input.recovery ?? null,
    focusMessageId: subject ? input.focusMessageId ?? null : null,
    suggestions: capability === 'ready' && subject?.kind === 'direct' && subject.avatar.kind === 'agent' && history?.status === 'new'
      ? DIRECT_STARTERS : [],
  };
}
