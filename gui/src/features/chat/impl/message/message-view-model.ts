/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §1.3, §1.5, §1.19a, §2.3):
 * - Message rows come only from controller messages (daemon history plus this tab's accepted sends); nothing is
 *   simulated. A row says whose it is (`me` / `other`), the name to show, its text split into plain text and
 *   `mobe://` references, a quoted message and its delivery.
 * - Delivery maps the shared lifecycle: `not-sent` and `pending` read as pending, `sent` shows nothing, `failed`
 *   and `unknown` stay on the row. An empty body held without its text (`bodyNotRecorded`) is kept apart from an
 *   empty message.
 * - Time separators open the first timed message and any message after five quiet minutes; labels are 今天 / 昨天
 *   with the clock, month/day this year and the full date before. A message without a time gets no separator.
 * - In a group the author's name shows on the first message of a run by one author; a direct chat never shows the
 *   name line, the subject pill names the peer.
 * - A `mobe://` reference is printable ASCII after the scheme; trailing punctuation (English or Chinese) stays
 *   text, so 「见mobe://x。」 links only `mobe://x`. Other schemes are plain text (P5 resolves the reference).
 * - `replyLabel` is the reply button's accessible name: 回复： and the first 30 characters (code points) of the
 *   whitespace-collapsed text.
 * - (layer B, P1-plan §1.5, §1.7) A group message names its mentions by member name; `@Name` in the text for one of
 *   those names is a mention token, longest name first, and only where `@` starts a word, so an address like
 *   a@b stays text. References are found inside the text runs left between tokens.
 */
import { isCanonicalUserUri } from '../../../../lib/user-address';
import type { ConversationMessage } from '../../../../state/gui-view-model';
import type { RecapBlockModel, RecapBlockOverlay } from './recap-model';

export type TextSegment =
  | { readonly kind: 'text'; readonly text: string }
  | { readonly kind: 'reference'; readonly ref: string }
  | { readonly kind: 'mention'; readonly name: string };

export interface QuoteModel {
  readonly messageId: string;
  readonly authorName: string;
  readonly excerpt: string;
}

export type DeliveryModel = 'pending' | 'failed' | 'unknown' | null;

export interface MessageItemModel {
  readonly kind: 'message';
  readonly atMs?: number;
  readonly id: string;
  readonly author: 'me' | 'other';
  readonly authorId: string | null;
  readonly authorName: string;
  readonly showAuthor: boolean;
  readonly text: string;
  readonly segments: readonly TextSegment[];
  readonly mentions: readonly string[];
  readonly quote: QuoteModel | null;
  readonly delivery: DeliveryModel;
  readonly receipt?: 'delivered' | 'expired' | 'unconfirmed';
  readonly bodyNotRecorded: boolean;
  readonly replyLabel: string;
  readonly recap?: RecapBlockModel;
}

export interface TimeSeparatorModel {
  readonly kind: 'time';
  readonly id: string;
  readonly label: string;
}

export interface SystemEventModel {
  readonly kind: 'event';
  readonly id: string;
  readonly text: string;
  readonly bodyNotRecorded?: true;
}

export type ChatItem = MessageItemModel | TimeSeparatorModel | SystemEventModel;

export interface ChatItemsContext {
  readonly kind: 'direct' | 'group';
  readonly now: number;
  readonly peerName: string;
  readonly selfId?: string;
  readonly canPublishRecap?: boolean;
  readonly isOwner?: boolean;
  readonly resolveName?: (principalId: string) => string;
  readonly recapOverlays?: ReadonlyMap<string, RecapBlockOverlay>;
}

const QUIET_MS = 5 * 60 * 1000;
const REFERENCE = /mobe:\/\/[\x21-\x7e]+/g;
const TRAILING = /[.,!?;:)\]}>'"，。！？、；：”’）》】]+$/;

function pad(value: number): string {
  return String(value).padStart(2, '0');
}

function startOfDay(atMs: number): number {
  const day = new Date(atMs);
  return new Date(day.getFullYear(), day.getMonth(), day.getDate()).getTime();
}

/** 今天 20:40, 昨天 15:30, 3/3 09:05 this year, 2025/12/3 09:05 before. */
export function timeSeparatorLabel(atMs: number, now: number): string {
  const date = new Date(atMs);
  const clock = `${pad(date.getHours())}:${pad(date.getMinutes())}`;
  const today = startOfDay(now);
  const day = startOfDay(atMs);
  if (day === today) return `今天 ${clock}`;
  const yesterday = new Date(today);
  yesterday.setDate(yesterday.getDate() - 1);
  if (day === yesterday.getTime()) return `昨天 ${clock}`;
  const monthDay = `${date.getMonth() + 1}/${date.getDate()}`;
  if (date.getFullYear() === new Date(now).getFullYear()) return `${monthDay} ${clock}`;
  return `${date.getFullYear()}/${monthDay} ${clock}`;
}

/** The accessible name of a message's reply button. */
export function replyLabel(text: string): string {
  const collapsed = text.trim().replace(/\s+/g, ' ');
  return `回复：${Array.from(collapsed).slice(0, 30).join('')}`;
}

/** Splits text into plain runs and `mobe://` references, keeping trailing punctuation as text. */
export function splitReferences(text: string): readonly TextSegment[] {
  const segments: TextSegment[] = [];
  let last = 0;
  const pushText = (value: string) => {
    if (!value) return;
    const previous = segments[segments.length - 1];
    if (previous?.kind === 'text') segments[segments.length - 1] = { kind: 'text', text: previous.text + value };
    else segments.push({ kind: 'text', text: value });
  };
  for (const match of text.matchAll(REFERENCE)) {
    const start = match.index ?? 0;
    if (start > 0 && /[a-z0-9]/i.test(text[start - 1] ?? '')) continue;
    const raw = match[0];
    const tail = raw.match(TRAILING)?.[0] ?? '';
    const ref = raw.slice(0, raw.length - tail.length);
    if (ref.length <= 'mobe://'.length) continue;
    pushText(text.slice(last, start));
    segments.push({ kind: 'reference', ref });
    last = start + ref.length;
  }
  pushText(text.slice(last));
  return segments;
}

function startsWord(text: string, index: number): boolean {
  return index === 0 || !/[A-Za-z0-9_.@-]/.test(text[index - 1] ?? '');
}

/** Splits a message into text, `@Name` mention tokens for the names it mentions, and `mobe://` references. */
export function messageSegments(text: string, mentionNames: readonly string[]): readonly TextSegment[] {
  const names = [...new Set(mentionNames.filter(name => name.length > 0))].sort((a, b) => b.length - a.length);
  if (names.length === 0) return splitReferences(text);
  const segments: TextSegment[] = [];
  const pushRun = (run: string) => {
    for (const segment of splitReferences(run)) {
      const previous = segments[segments.length - 1];
      if (segment.kind === 'text' && previous?.kind === 'text') {
        segments[segments.length - 1] = { kind: 'text', text: previous.text + segment.text };
      } else {
        segments.push(segment);
      }
    }
  };
  let last = 0;
  let index = text.indexOf('@');
  while (index !== -1) {
    const name = startsWord(text, index) ? names.find(candidate => text.startsWith(candidate, index + 1)) : undefined;
    if (name) {
      pushRun(text.slice(last, index));
      segments.push({ kind: 'mention', name });
      last = index + 1 + name.length;
      index = text.indexOf('@', last);
    } else {
      index = text.indexOf('@', index + 1);
    }
  }
  pushRun(text.slice(last));
  return segments;
}

function deliveryOf(message: ConversationMessage): DeliveryModel {
  switch (message.delivery) {
    case 'not-sent':
    case 'pending': return 'pending';
    case 'failed': return 'failed';
    case 'unknown': return 'unknown';
    default: return null;
  }
}

function timeOf(message: ConversationMessage): number | null {
  if (!message.createdAt) return null;
  const atMs = Date.parse(message.createdAt);
  return Number.isFinite(atMs) ? atMs : null;
}

function authorKey(message: ConversationMessage): string {
  return message.author === 'user' ? 'me' : message.authorId ?? message.authorName ?? 'other';
}

const ADDRESS = /^(?:user:|agent:|u\.[0-9a-f-]{36}$)/i;

/** The publisher's name, or null when only an address or id is known; the daemon falls back to either. */
function publisherName(id: string | null, name: string | null | undefined): string | null {
  return name && name !== id && !ADDRESS.test(name) ? name : null;
}

function recapModelOf(
  message: ConversationMessage,
  overlay: RecapBlockOverlay | undefined,
  mine: boolean,
  context: ChatItemsContext,
): RecapBlockModel {
  const authorId = message.authorId ?? (mine ? context.selfId ?? null : null);
  const currentOverlay = currentRecapOverlay(message, overlay);
  const editedAtMs = currentOverlay?.editedAtMs ?? message.editedAtMs ?? null;
  const published = currentOverlay?.published ?? message.published ?? false;
  const publishedBy = currentOverlay?.publishedBy !== undefined ? currentOverlay.publishedBy : (message.publishedBy ?? null);
  const publishedAtMs = currentOverlay?.publishedAtMs !== undefined ? currentOverlay.publishedAtMs : (message.publishedAtMs ?? null);
  const publishedVersionMs = currentOverlay?.publishedVersionMs !== undefined
    ? currentOverlay.publishedVersionMs
    : message.publishedVersionMs ?? null;
  const publishedByLabel = currentOverlay?.publishedByLabel !== undefined
    ? publisherName(publishedBy, currentOverlay.publishedByLabel)
    : publishedBy === null
      ? null
      : context.selfId && publishedBy === context.selfId
        ? null
        : publisherName(publishedBy, context.resolveName?.(publishedBy));
  const isAuthor = mine || Boolean(context.selfId && authorId === context.selfId);
  const isPublisher = Boolean(context.selfId && publishedBy === context.selfId);
  return {
    blockId: message.id,
    authorId,
    tags: currentOverlay?.tags ?? message.tags ?? [],
    editedAtMs,
    editedLabel: editedAtMs !== null ? timeSeparatorLabel(editedAtMs, context.now) : null,
    published,
    publishedBy,
    publishedByLabel,
    publishedAtMs,
    publishedVersionMs,
    canEdit: isAuthor && !published,
    canPublish: context.canPublishRecap === true,
    canUnpublish: published && (isAuthor || isPublisher || context.isOwner === true),
    ...(currentOverlay?.operation ? { operation: currentOverlay.operation } : {}),
    ...(currentOverlay?.notice ? { notice: currentOverlay.notice } : {}),
  };
}

function currentRecapOverlay(
  message: ConversationMessage,
  overlay: RecapBlockOverlay | undefined,
): RecapBlockOverlay | undefined {
  if (overlay === undefined) return undefined;
  if (overlay.editedAtMs !== undefined && message.editedAtMs !== undefined
    && overlay.editedAtMs < message.editedAtMs) return undefined;
  if (overlay.publishedVersionMs != null && message.publishedVersionMs != null
    && overlay.publishedVersionMs < message.publishedVersionMs) return undefined;
  return overlay;
}

/** The chat stream: time separators, event lines and message rows, in history order. */
export function chatItems(messages: readonly ConversationMessage[], context: ChatItemsContext): readonly ChatItem[] {
  const items: ChatItem[] = [];
  const recapIds = new Set(messages.filter(row => row.blockKind === 'recap').map(row => row.id));
  let lastAtMs: number | null = null;
  let lastAuthor: string | null = null;
  for (const message of messages) {
    const atMs = timeOf(message);
    if (atMs !== null && (lastAtMs === null || atMs - lastAtMs >= QUIET_MS)) {
      items.push({ kind: 'time', id: `time:${message.id}`, label: timeSeparatorLabel(atMs, context.now) });
      lastAuthor = null;
    }
    if (atMs !== null) lastAtMs = atMs;
    if (message.membershipEvent || message.author === 'system') {
      items.push({ kind: 'event', id: message.id, text: message.text,
        ...(message.bodyNotRecorded ? { bodyNotRecorded: true } : {}) });
      lastAuthor = null;
      continue;
    }
    const mine = message.author === 'user';
    const delivery = mine ? deliveryOf(message) : null;
    const key = authorKey(message);
    const isRecap = message.blockKind === 'recap';
    const overlay = isRecap ? context.recapOverlays?.get(message.id) : undefined;
    const currentOverlay = isRecap ? currentRecapOverlay(message, overlay) : undefined;
    const recap = isRecap ? recapModelOf(message, currentOverlay, mine, context) : undefined;
    const quotedRecap = message.replyTo !== undefined && recapIds.has(message.replyTo.messageId);
    const name = mine ? '我' : context.kind === 'direct' ? context.peerName : message.authorName ?? message.authorId ?? context.peerName;
    const text = currentOverlay?.text ?? message.text;
    items.push({
      kind: 'message',
      ...(atMs === null ? {} : { atMs }),
      id: message.id,
      author: mine ? 'me' : 'other',
      authorId: mine ? null : message.authorId ?? null,
      authorName: name,
      showAuthor: context.kind === 'group' && !mine && lastAuthor !== key,
      text,
      segments: recap ? splitReferences(text) : messageSegments(text, message.mentions ?? []),
      mentions: message.mentions ?? [],
      quote: message.replyTo ? { ...message.replyTo,
        ...(quotedRecap ? { authorName: `${context.peerName} · Recap` } : {}) } : null,
      delivery,
      ...(mine && context.kind === 'direct' && isCanonicalUserUri(message.targetId)
        && !message.bodyNotRecorded && !isRecap && !delivery
        ? { receipt: message.deliveryReceipt ?? 'unconfirmed' } : {}),
      bodyNotRecorded: !recap && message.bodyNotRecorded === true,
      replyLabel: replyLabel(text),
      ...(recap ? { recap } : {}),
    });
    lastAuthor = key;
  }
  return items;
}
