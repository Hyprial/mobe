/**
 * Decision record (GUI rework P5, 2026-12-09; conversation recap blocks #746, 2026-12-13):
 * - Adapters answer with outcomes, never throw. A read is `ok`, `method-refused` (handled by §4.7
 *   `useNotifyUnavailable`) or `error`. A write is `accepted`, `refused`, `unknown`, `not-started` or
 *   `method-refused`.
 * - Copy is mapped from error codes only, never from method names. `ORG_SPACE_NOT_JOINED` shows its own sentence
 *   without a retry and fakes no empty list.
 * - A missing or inaccessible live block (`BLOCK_NOT_FOUND`, `CONVERSATION_NOT_FOUND`, `CONVERSATION_NOT_MEMBER`)
 *   says 「原动态已不存在或你无权查看。」 without using unavailable-copy ledger vocabulary.
 */
import { ClientError, methodRefusal } from '../../../../client';

export type FeedReadOutcome<T> =
  | { readonly status: 'ok'; readonly value: T }
  | { readonly status: 'method-refused'; readonly code: string; readonly source: string }
  | { readonly status: 'error'; readonly code: string | null };

export type FeedWriteOutcome<T> =
  | { readonly status: 'accepted'; readonly value: T }
  | { readonly status: 'refused'; readonly code: string }
  | { readonly status: 'unknown' }
  | { readonly status: 'not-started'; readonly code: string | null }
  | { readonly status: 'method-refused'; readonly code: string; readonly source: string };

export const FEED_COPY = {
  empty: '还没有动态。',
  visibility: '这里只显示本机可读取的对话中已发布的小结。换设备后，请先查看原对话是否可见。',
  emptyFiltered: '暂无符合筛选的动态。',
  showAll: '查看全部动态',
  loadMore: '加载更多',
  loadFailed: '动态加载失败',
  retry: '重试',
  notJoined: '这个组织的动态空间尚未就绪。',
  postUnavailable: '原动态已不存在或你无权查看。',
  refInvalid: '分享链接无法打开。请核对完整链接。',
  orgMismatch: '当前组织无法打开这条动态。请切换到分享所属组织。',
  copied: '链接已复制。',
  unpublished: '已从动态下架。',
  replyUnknown: '续写结果未知；请在对话中确认是否已发出。',
  unknownWriteRead: '操作结果未知，已重新读取当前状态。',
  unknownWriteReadFailed: '操作结果未知，暂时无法读取当前状态，请稍后刷新核对。',
  replyNotMember: '只有来源群成员可以续写。',
  repliesFailed: '评论加载失败',
  writeFailed: '操作未完成，已恢复为 daemon 的状态。',
} as const;

export const NOT_JOINED = 'ORG_SPACE_NOT_JOINED';
const BLOCK_GONE = new Set(['BLOCK_NOT_FOUND', 'CONVERSATION_NOT_FOUND', 'CONVERSATION_NOT_MEMBER']);

export function isBlockGone(code: string | null): boolean {
  return code !== null && BLOCK_GONE.has(code);
}

export function readFailure<T>(error: unknown, method: string): FeedReadOutcome<T> {
  const refusal = methodRefusal(error);
  if (refusal !== null) return { status: 'method-refused', code: refusal.code, source: refusal.source ?? method };
  if (error instanceof ClientError) return { status: 'error', code: error.code };
  return { status: 'error', code: null };
}

export function writeFailure<T>(error: unknown, method: string): FeedWriteOutcome<T> {
  const refusal = methodRefusal(error);
  if (refusal !== null) return { status: 'method-refused', code: refusal.code, source: refusal.source ?? method };
  if (error instanceof ClientError && error.dispatch === 'not-dispatched') return { status: 'not-started', code: error.code };
  if (error instanceof ClientError && error.dispatch === 'unknown') return { status: 'unknown' };
  if (error instanceof ClientError && error.code === 'SUBMIT_OUTCOME_UNKNOWN') return { status: 'unknown' };
  if (error instanceof ClientError && error.kind === 'domain') return { status: 'refused', code: error.code };
  return { status: 'unknown' };
}
