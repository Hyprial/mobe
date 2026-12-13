/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.10, §1.19a, §2.3, §4.2 C10, layer D):
 * - Pure local search over the shared recent-conversation directory: empty query lists the first 4 recent
 *   conversations; non-empty query matches conversation title and real message preview (from `conversations.unread.list`)
 *   case-insensitively and returns at most 9 results.
 * - Without the `unread` port (or for conversations whose `preview` is null), `row.hasPreview` is false so only the
 *   conversation title is matched and the 「还没有消息」 placeholder never produces false matches.
 * - `wholeMobeReference` detects a pasted string that is solely a `mobe://…` reference (trimmed, no internal
 *   whitespace) so the popover closes and navigates straight to the feed without searching.
 * - `highlightSegments` splits matched substrings for bold rendering without HTML injection.
 */
import type { AvatarSubject } from '../../../components/avatar';
import { recentAvatarSubject, type RecentRow, type RecentsStatus } from '../../chat';

export const EMPTY_QUERY_LIMIT = 4;
export const SEARCH_RESULT_LIMIT = 9;

export interface SearchHighlightSegment {
  readonly text: string;
  readonly match: boolean;
}

export interface SearchResultItem {
  readonly conversationId: string;
  readonly title: string;
  readonly titleSegments: readonly SearchHighlightSegment[];
  readonly preview: string | null;
  readonly previewSegments: readonly SearchHighlightSegment[] | null;
  readonly avatar: AvatarSubject;
}

export type SearchStatus = RecentsStatus;

export interface SearchViewModel {
  readonly status: SearchStatus;
  readonly query: string;
  readonly results: readonly SearchResultItem[];
  readonly error: string | null;
}

export interface SearchActions {
  readonly destinations?: readonly { readonly title: string; readonly open: () => void }[];
  readonly onQuery: (query: string) => void;
  readonly onOpen: (conversationId: string) => void;
  readonly onOpenReference: (shareLink: string) => void;
  readonly onRetry?: () => void;
}

export interface SearchModelInput {
  readonly directoryStatus: RecentsStatus;
  readonly rows: readonly RecentRow[];
  readonly query: string;
  readonly error?: string | null;
}

/** Returns the trimmed reference when the whole text is a single `mobe://` reference, otherwise null. */
export function wholeMobeReference(text: string): string | null {
  const trimmed = text.trim();
  if (!trimmed.startsWith('mobe://')) return null;
  if (trimmed.length <= 'mobe://'.length || /\s/.test(trimmed)) return null;
  return trimmed;
}

/** Splits `text` into alternating plain and matched runs for case-insensitive highlighting. */
export function highlightSegments(text: string, query: string): readonly SearchHighlightSegment[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return [{ text, match: false }];
  const lower = text.toLowerCase();
  const segments: SearchHighlightSegment[] = [];
  let cursor = 0;
  let index = lower.indexOf(needle, cursor);
  while (index !== -1) {
    if (index > cursor) segments.push({ text: text.slice(cursor, index), match: false });
    segments.push({ text: text.slice(index, index + needle.length), match: true });
    cursor = index + needle.length;
    index = lower.indexOf(needle, cursor);
  }
  if (cursor < text.length) segments.push({ text: text.slice(cursor), match: false });
  return segments.length > 0 ? segments : [{ text, match: false }];
}

function toResultItem(row: RecentRow, query: string): SearchResultItem {
  const preview = row.hasPreview ? row.preview : null;
  return {
    conversationId: row.conversationId,
    title: row.title,
    titleSegments: highlightSegments(row.title, query),
    preview,
    previewSegments: preview !== null ? highlightSegments(preview, query) : null,
    avatar: recentAvatarSubject(row),
  };
}

/** Builds the search popover view model from the directory snapshot and current query string. */
export function searchViewModel(input: SearchModelInput): SearchViewModel {
  const query = input.query;
  if (input.rows.length === 0) {
    if (input.directoryStatus === 'loading') {
      return { status: 'loading', query, results: [], error: null };
    }
    if (input.directoryStatus === 'error') {
      return { status: 'error', query, results: [], error: input.error ?? null };
    }
    if (input.directoryStatus === 'unavailable' || input.directoryStatus === 'unconfirmed') {
      return { status: input.directoryStatus, query, results: [], error: null };
    }
    return { status: 'empty', query, results: [], error: null };
  }

  const needle = query.trim().toLowerCase();
  const matched = needle
    ? input.rows
      .filter((row) => row.title.toLowerCase().includes(needle)
        || (row.hasPreview && row.preview !== null && row.preview.toLowerCase().includes(needle)))
      .slice(0, SEARCH_RESULT_LIMIT)
    : input.rows.slice(0, EMPTY_QUERY_LIMIT);

  const results = matched.map((row) => toResultItem(row, query));
  return {
    status: results.length > 0 ? 'ready' : 'empty',
    query,
    results,
    error: null,
  };
}
