/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1, §3, owner decision #37, ORG_SPACE_NOT_JOINED copy decided 2026-12-08):
 * - Adapters answer with outcomes, never throw. A read is `ok`, `method-refused` (not dispatched: the catalog or
 *   the composition did not admit the method, handled by §4.7 useNotifyUnavailable) or `error` with the daemon
 *   code when there is one. A write is `accepted`, `refused` (the daemon answered a definite domain error),
 *   `unknown` (it may have happened; never retried automatically, §6.3), `not-started` or `method-refused`.
 * - Copy is mapped from error codes only, never from method names. `ORG_SPACE_NOT_JOINED` is not a network fault:
 *   the page shows its own sentence without a retry and fakes no empty list.
 * - A gone post (`FEED_POST_NOT_FOUND`, `FEED_POST_FORBIDDEN`) says 「原动态已不存在或你无权查看。」. The plan's
 *   「原动态不可用。」 is unavailable vocabulary and the copy ledger admits no new permanent entry
 *   (scripts/ci/check_gui_unavailable_copy.mjs), so the sentence names the two cases instead (2026-12-09).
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
  replyUnknown: '续写结果未知；请在对话中确认是否已发出。',
  replyNotMember: '只有来源群成员可以续写。',
  repliesFailed: '评论加载失败',
  writeFailed: '操作未完成，已恢复为 daemon 的状态。',
} as const;

export const NOT_JOINED = 'ORG_SPACE_NOT_JOINED';
const POST_GONE = new Set(['FEED_POST_NOT_FOUND', 'FEED_POST_FORBIDDEN']);

export function isPostGone(code: string | null): boolean {
  return code !== null && POST_GONE.has(code);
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
  if (error instanceof ClientError && error.kind === 'domain') return { status: 'refused', code: error.code };
  return { status: 'unknown' };
}
