import type { HistoryMode, HistoryPage } from './message-read-api';

export type HistoryQuery = readonly [cursor?: string, mode?: HistoryMode];
type Completeness = NonNullable<HistoryPage['pageCompleteness']>;

export interface HistoryProgress {
  readonly headCursor?: string | null;
  readonly nextCursor?: string | null;
  readonly olderCursor?: string;
  readonly pendingHistory?: ReadonlyMap<HistoryQuery, Completeness | 'retry'>;
  readonly pageCompleteness?: Completeness;
  readonly recordAvailable?: boolean;
  readonly historyEmpty?: boolean;
}

export const TAIL_HISTORY_QUERY = [undefined, 'tail'] as const;
export const EMPTY_HISTORY_PROGRESS: HistoryProgress = {
  headCursor: null, nextCursor: null, olderCursor: undefined, pendingHistory: undefined,
  pageCompleteness: undefined, recordAvailable: undefined, historyEmpty: undefined,
};

export function nextHistoryQuery(current: HistoryProgress, fallback: HistoryQuery): HistoryQuery {
  return current.pendingHistory?.keys().next().value ?? fallback;
}

export function applyHistoryPage(
  current: HistoryProgress,
  query: HistoryQuery,
  page: HistoryPage,
  loadingOlder = false,
): HistoryProgress {
  const [cursor, mode] = query;
  const initialRange = cursor === undefined && mode !== 'after';
  const after = mode === 'after';
  const olderCursor = loadingOlder ? cursor : current.olderCursor;
  const nextOlder = page.nextOlderCursor === undefined ? page.nextCursor : page.nextOlderCursor;
  const updateOlder = initialRange ? olderCursor === undefined : !after && cursor === olderCursor;
  const completeness = page.recordAvailable === false ? 'unknown' : page.pageCompleteness ?? 'unknown';
  const pending = new Map(current.pendingHistory);
  const previous = [...pending.keys()].find(([start, kind]) => start === cursor && kind === mode);
  const incomplete = previous && pending.get(previous) !== 'retry';
  if (previous) pending.delete(previous);
  if (completeness === 'syncing' || (incomplete && completeness === 'unknown')) pending.set(query, completeness);

  return {
    pendingHistory: pending,
    olderCursor,
    pageCompleteness: [...pending.values()].includes('syncing') ? 'syncing' : pending.size ? 'unknown' : completeness,
    recordAvailable: page.recordAvailable,
    historyEmpty: initialRange
      ? completeness === 'complete' && page.entries.length === 0 && !nextOlder && !page.headCursor
      : current.historyEmpty && page.entries.length === 0,
    ...(initialRange && completeness !== 'syncing' && page.recordAvailable !== false
      ? { headCursor: page.headCursor ?? null } : { headCursor: current.headCursor }),
    ...(after && completeness !== 'syncing' && page.recordAvailable !== false && page.entries.length > 0
      && !(incomplete && completeness === 'unknown')
      ? { headCursor: page.nextCursor ?? page.headCursor ?? cursor } : {}),
    ...(updateOlder ? { nextCursor: nextOlder === cursor ? null : nextOlder } : {}),
  };
}

export function historyNotice(history: HistoryProgress): string | undefined {
  if (history.recordAvailable === false) return '本次读取仅返回本地队列中的消息。';
  if (history.pageCompleteness === 'syncing') return '历史消息正在同步';
  if (history.pageCompleteness === 'unknown') return '历史消息的完整性尚未确认。';
  return undefined;
}

export const HISTORY_RETRY_NOTICE = '消息更新仍未完成，请重试。';

export function historyNeedsRetry(progress: HistoryProgress): boolean {
  return Boolean(progress.pendingHistory?.size);
}

export function rememberOlderRead(current: HistoryProgress, query: HistoryQuery): HistoryProgress {
  const pending = new Map(current.pendingHistory);
  if (![...pending.keys()].some(([cursor, mode]) => cursor === query[0] && mode === query[1])) {
    pending.set(query, 'retry');
  }
  return { pendingHistory: pending };
}
