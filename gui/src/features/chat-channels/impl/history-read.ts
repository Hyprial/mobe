import type { ConversationMessage } from '../../../state/gui-view-model';
import type { HistoryPage } from './message-read-api';
import type { ConnectedChatEntry } from './connected-chat-types';
import {
  applyHistoryPage, EMPTY_HISTORY_PROGRESS, historyNeedsRetry, nextHistoryQuery, TAIL_HISTORY_QUERY,
  type HistoryProgress, type HistoryQuery,
} from './history-progress';
import { historyErrorCode } from './history-queue';

type ReadPage = (...query: HistoryQuery) => Promise<HistoryPage>;

export interface HistoryWindow {
  readonly pages: readonly HistoryPage[];
  readonly progress: HistoryProgress;
}

export function restoreHistory(kept: ConnectedChatEntry, sent: readonly ConversationMessage[]): Partial<ConnectedChatEntry> {
  const { operation: _operation, pendingMessage: _pending, notice: _notice, ...history } = kept;
  const ids = new Set(history.messages.map(row => row.id));
  return {
    ...history, loadingMore: false,
    messages: [...history.messages, ...sent.filter(row => !ids.has(row.id))],
  };
}

interface HistoryRead {
  readonly read: ReadPage;
  readonly current: () => HistoryProgress;
  readonly fresh: () => boolean;
  readonly apply: (query: HistoryQuery, page: HistoryPage) => void;
  readonly mergeRecent?: (page: HistoryPage) => void;
  readonly replace: (window: HistoryWindow) => void;
}

function cursorError(error: unknown): boolean {
  return historyErrorCode(error) === 'INVALID_ARGUMENT';
}

function stalledCursor(): Error {
  return new Error('历史消息游标未前进，请刷新消息。');
}

async function readChanges(history: HistoryRead, reset: boolean): Promise<'done' | 'invalid' | 'retry'> {
  const current = history.current();
  const head = current.headCursor;
  const fallback = head ? [head, 'after'] as const : TAIL_HISTORY_QUERY;
  let query = reset ? fallback : nextHistoryQuery(current, fallback);
  const visited = new Set<string>();
  while (history.fresh()) {
    const [cursor, mode] = query;
    let page: HistoryPage;
    try {
      if (cursor && mode === 'after') visited.add(cursor);
      page = await history.read(...query);
    } catch (error) {
      if (cursor && cursorError(error)) return 'invalid';
      throw error;
    }
    if (!history.fresh()) return 'done';
    if (mode === 'after' && page.nextCursor && (visited.has(page.nextCursor) || !page.entries.length)) {
      throw stalledCursor();
    }
    history.apply(query, page);
    if (page.pageCompleteness === 'syncing' || page.recordAvailable === false) return 'done';
    if (!reset && history.mergeRecent && mode === 'after' && !page.nextCursor
        && !historyNeedsRetry(history.current()) && history.fresh()) {
      const recent = await history.read(...TAIL_HISTORY_QUERY);
      if (!history.fresh()) return 'done';
      if (recent.pageCompleteness === 'syncing' || recent.recordAvailable === false) return 'retry';
      history.mergeRecent(recent);
    }
    if (mode === 'after' && page.nextCursor && history.current().headCursor === page.nextCursor) {
      query = [page.nextCursor, 'after'];
    } else if (mode === 'older' && head) {
      query = [head, 'after'];
    } else {
      return 'done';
    }
  }
  return 'done';
}

async function readWindow(history: HistoryRead, loaded: readonly ConversationMessage[]): Promise<HistoryWindow | null> {
  const previous = loaded.filter(row => row.delivery === undefined);
  const oldestId = previous[0]?.id;
  const tail = await history.read(...TAIL_HISTORY_QUERY);
  const pages = [tail];
  let progress = applyHistoryPage(EMPTY_HISTORY_PROGRESS, TAIL_HISTORY_QUERY, tail);
  if (!history.fresh()) return null;
  if (tail.pageCompleteness === 'syncing' || tail.recordAvailable === false) return null;
  const tailWindow = { pages: [tail], progress };
  if (!oldestId || tail.entries.some(row => row.messageId === oldestId)) return tailWindow;

  const maxOlderPages = Math.ceil(previous.length / Math.max(1, tail.entries.length)) + 2;
  const visited = new Set<string>();
  for (let index = 0; index < maxOlderPages && progress.nextCursor && history.fresh(); index += 1) {
    const cursor = progress.nextCursor;
    if (visited.has(cursor)) return tailWindow;
    visited.add(cursor);
    const query = [cursor, 'older'] as const;
    let page: HistoryPage;
    try {
      page = await history.read(...query);
    } catch (error) {
      if (cursorError(error)) return tailWindow;
      throw error;
    }
    if (!history.fresh()) return null;
    if (page.pageCompleteness === 'syncing' || page.recordAvailable === false) return null;
    const next = page.nextOlderCursor === undefined ? page.nextCursor : page.nextOlderCursor;
    if (next && (visited.has(next) || !page.entries.length)) return tailWindow;
    progress = { ...progress, ...applyHistoryPage(progress, query, page, true) };
    pages.push(page);
    if (page.entries.some(row => row.messageId === oldestId) || !progress.nextCursor) return { pages, progress };
  }
  return tailWindow;
}

export async function refreshHistory(
  history: HistoryRead,
  reset: boolean,
  loaded: readonly ConversationMessage[],
): Promise<boolean> {
  const hasCursor = Boolean(history.current().headCursor);
  const result = !reset || hasCursor ? await readChanges(history, reset) : 'done';
  if (!history.fresh()) return false;
  if (result === 'retry') return true;
  if (reset || result === 'invalid') {
    const window = await readWindow(history, loaded);
    if (!history.fresh()) return false;
    if (!window) return true;
    history.replace(window);
  }
  return historyNeedsRetry(history.current());
}
