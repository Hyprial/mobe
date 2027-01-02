/**
 * Decision record (conversation recap blocks #746, 2026-12-13):
 * - Recaps are typed blocks (`kind: 'recap'`) returned inline by `conversations.history`, never separate anchored
 *   records.
 * - Editing body and tags goes through author-only `conversations.block.edit`; publish and unpublish go through
 *   the idempotent `feed.blocks.publish` boolean switch.
 */
import type { FeedWriteOutcome } from '../../../feed';

export interface RecapBlockEditInput {
  readonly conversationId: string;
  readonly blockId: string;
  readonly message?: string;
  readonly tags?: readonly string[];
  readonly expectedEditedAtMs?: number | null;
}

export interface RecapBlockEditResult {
  readonly conversationId: string;
  readonly blockId: string;
  readonly kind: 'message' | 'recap';
  readonly message: string;
  readonly tags?: readonly string[];
  readonly editedAtMs: number;
}

export interface RecapPublishParty {
  readonly id: string;
  readonly kind: 'user' | 'agent';
  readonly displayName: string;
}

export interface RecapPublishResult {
  readonly conversationId: string;
  readonly blockId: string;
  readonly published: boolean;
  readonly publishedBy: RecapPublishParty | null;
  readonly publishedAtMs: number | null;
  readonly publishedVersionMs?: number | null;
  readonly operationConfirmed?: boolean;
}

export interface RecapPublishParams {
  readonly conversationId: string;
  readonly blockId: string;
  readonly published: boolean;
  readonly expectedMessage?: string;
  readonly expectedTags?: readonly string[];
  readonly expectedEditedAtMs?: number | null;
  readonly expectedPublishedAtMs?: number | null;
  readonly expectedPublishedVersionMs?: number | null;
  readonly expectedOperationKey?: string;
  readonly publicationOperationKey?: string;
  readonly confirmOnly?: boolean;
}

export type RecapPublishOutcome = FeedWriteOutcome<RecapPublishResult>;

export interface RecapBlockOverlay {
  readonly text?: string;
  readonly tags?: readonly string[];
  readonly editedAtMs?: number;
  readonly published?: boolean;
  readonly publishedBy?: string | null;
  readonly publishedByLabel?: string | null;
  readonly publishedAtMs?: number | null;
  readonly publishedVersionMs?: number | null;
  readonly operation?: 'editing' | 'publishing' | 'unpublishing';
  readonly notice?: string;
}

export interface RecapBlockModel {
  readonly blockId: string;
  readonly authorId: string | null;
  readonly tags: readonly string[];
  readonly editedAtMs: number | null;
  readonly editedLabel: string | null;
  readonly published: boolean;
  readonly publishedBy: string | null;
  readonly publishedByLabel: string | null;
  readonly publishedAtMs: number | null;
  readonly publishedVersionMs: number | null;
  readonly canEdit: boolean;
  readonly canPublish: boolean;
  readonly canUnpublish: boolean;
  readonly operation?: 'editing' | 'publishing' | 'unpublishing';
  readonly notice?: string;
}

export interface RecapActions {
  readonly onEditRecap?: (blockId: string, update: {
    readonly message: string;
    readonly tags: readonly string[];
    readonly expectedEditedAtMs?: number | null;
  }) => Promise<boolean>;
  readonly onPublishRecap?: (blockId: string, confirmation?: {
    readonly message: string;
    readonly tags: readonly string[];
    readonly editedAtMs: number | null;
    readonly publishedAtMs?: number | null;
    readonly publishedVersionMs?: number | null;
  }) => void;
  readonly onUnpublishRecap?: (blockId: string, confirmation?: {
    readonly message: string;
    readonly tags: readonly string[];
    readonly editedAtMs: number | null;
    readonly publishedAtMs?: number | null;
    readonly publishedVersionMs?: number | null;
  }) => void;
  readonly onOpenPublication?: (sourceId?: string) => void;
  readonly onViewFeedBlock?: (blockId: string) => void;
}

const MAX_TAGS = 8;
const MAX_TAG_LENGTH = 32;
const TAG_PATTERN = /^[^#\s]+$/;

export function parseRecapTags(raw: string): readonly string[] {
  const tags: string[] = [];
  const seen = new Set<string>();
  for (const part of raw.split(/[,，\s]+/)) {
    const cleaned = part.trim().replace(/^#+/, '');
    if (!cleaned || cleaned.length > MAX_TAG_LENGTH || !TAG_PATTERN.test(cleaned) || seen.has(cleaned)) continue;
    seen.add(cleaned);
    tags.push(cleaned);
    if (tags.length >= MAX_TAGS) break;
  }
  return tags;
}

export function publishedLine(recap: Pick<RecapBlockModel, 'published' | 'publishedByLabel'>): string {
  if (!recap.published) return '';
  return recap.publishedByLabel ? `${recap.publishedByLabel} 已发布到动态` : '已发布到动态';
}
