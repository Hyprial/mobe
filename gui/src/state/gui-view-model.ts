/**
 * Presentation-only view models for the fixture-mode GUI slice.
 *
 * These types describe what the shared pages render; they are not a wire
 * protocol and do not define operations, authentication, transport or
 * permission semantics. This batch ships only a placeholder adapter and an
 * explicit HTTP 501 response. The later contract batch owns the formal
 * business contract; no live adapter exists here.
 *
 * Decision record (GUI rework F, critic-486 m5, 2026-12-09): the message list helpers that lived in
 * `state/messages.ts` are defined here, next to the one type they operate on. The state directory had eight
 * files where the layout limit allows seven; nothing outside `state/` imported the old file. The module still
 * imports nothing.
 */

export type { GuiPage } from './routes';

export type TargetAvailability =
  | 'available'
  | 'needs-connection'
  | 'disabled';

export interface SessionTarget {
  readonly id: string;
  readonly orgs?: readonly string[];
  readonly agentId?: string | null;
  readonly kind: 'agent' | 'human' | 'group';
  readonly displayName: string;
  readonly role: string;
  readonly availability: TargetAvailability;
  readonly avatarTone: 'green' | 'lilac' | 'peach' | 'grey';
  readonly modelServiceId?: string;
  readonly capabilities: readonly string[];
}

/**
 * Neutral agent view model: a session target plus the model-service label the
 * shared chat/agent views render. Product state carries this view; fixture
 * instances live under `dev/fixtures/`.
 */
export interface SessionAgent extends SessionTarget {
  readonly modelLabel: string;
}

/**
 * Presentation state for a message delivery.
 *
 * The adapter owns the real operation and the decision to retry; the UI must
 * not repeat an ambiguous write. `unknown` means the original request must be
 * checked before any retry, not that the write failed.
 */
export type MessageDeliveryState =
  | 'not-sent'
  | 'pending'
  | 'sent'
  | 'failed'
  | 'unknown';

export interface MessageReplyReference {
  readonly messageId: string;
  readonly authorName: string;
  readonly excerpt: string;
}

/** Where a message of the reader is, as the daemon computed it; `agent` names whose state it is in a group. */
export interface MessageState {
  readonly state: string;
  readonly reason?: string;
  readonly agent?: string;
}

export interface MessageReaction {
  readonly label: string;
  readonly by: readonly string[];
}

export interface ConversationMessage {
  readonly id: string;
  readonly targetId: string;
  readonly author: 'user' | 'assistant' | 'system';
  readonly text: string;
  readonly createdAt?: string;
  /** Absent for seeded fixture history; local sends use `not-sent`. */
  readonly delivery?: MessageDeliveryState;
  readonly deliveryReceipt?: 'delivered' | 'expired';
  /** Absent until the daemon reports states; then `deliveryReceipt` is not used. */
  readonly states?: readonly MessageState[];
  readonly reactions?: readonly MessageReaction[];
  /** The conversation holds this message without its body; `text` is empty. */
  readonly bodyNotRecorded?: boolean;
  readonly authorId?: string;
  readonly authorName?: string;
  readonly replyTo?: MessageReplyReference;
  readonly mentions?: readonly string[];
  readonly membershipEvent?: boolean;
  readonly blockKind?: 'message' | 'recap';
  readonly tags?: readonly string[];
  readonly editedAtMs?: number;
  readonly published?: boolean;
  readonly publishedBy?: string;
  readonly publishedAtMs?: number;
}

export interface ConnectionSummary {
  readonly id: string;
  readonly kind: 'model' | 'adapter';
  readonly label: string;
  readonly detail: string;
  readonly status: 'connected' | 'unconfigured' | 'disabled';
  readonly usedBy: number;
  readonly isDefault?: boolean;
}

/**
 * Merge messages by their authoritative id.
 *
 * A later entry with the same id replaces the earlier one, while the first
 * position is kept. This prevents a replayed event or a reconnect snapshot from
 * rendering the same message twice. Fixture sends use local ids; a future
 * adapter must replace them with the ids returned by the canonical contract.
 */
export function mergeMessagesById(
  messages: readonly ConversationMessage[],
): readonly ConversationMessage[] {
  const byId = new Map<string, ConversationMessage>();
  for (const message of messages) {
    byId.set(message.id, message);
  }
  return [...byId.values()];
}

export function upsertMessage(
  messages: readonly ConversationMessage[],
  message: ConversationMessage,
): readonly ConversationMessage[] {
  return mergeMessagesById([...messages, message]);
}

/**
 * Merge a reconnect snapshot with incremental events that arrived afterwards.
 *
 * Snapshot entries come first so their original positions are kept; later
 * events replace the content of the same authoritative id. Repeating an event
 * only replaces its content again and never adds another row.
 */
export function mergeReconnectSnapshot(
  snapshot: readonly ConversationMessage[],
  events: readonly ConversationMessage[],
): readonly ConversationMessage[] {
  return mergeMessagesById([...snapshot, ...events]);
}

/**
 * Replace one optimistic local placeholder with the canonical server message.
 *
 * The local id is only a lookup key for the placeholder. The canonical message
 * must carry an authoritative id; a `local-*` id is rejected instead of being
 * promoted into authoritative history. If the canonical id already exists, the
 * later content wins and the existing position is kept.
 *
 * This is a pure adapter-facing helper, not a live adapter: no real service is
 * connected in this slice, and fixture sends still use `local-*` placeholders.
 */
export function reconcileLocalMessage(
  messages: readonly ConversationMessage[],
  localId: string,
  authoritative: ConversationMessage,
): readonly ConversationMessage[] {
  if (authoritative.id === localId || authoritative.id.startsWith('local-')) {
    throw new Error(
      'authoritative message id must come from the canonical source',
    );
  }
  return upsertMessage(
    messages.filter((message) => message.id !== localId),
    authoritative,
  );
}
