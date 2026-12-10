/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.9, §2.5, §5.5):
 * - Maps the union of all daemon error codes declared on `avatar.list`, `avatar.set`,
 *   `avatar.image.read`, and `avatar.image.upload.{begin,append,commit}` into UI copy.
 * - Lives in `features/avatar` and classifies `ClientError` / `DomainError` / `MethodRefusedError`
 *   directly from `src/client` so `features/avatar` never depends on `features/agents`.
 * - Unknown dispatch and non-client failures always report an unknown outcome; raw `error.message`
 *   is never echoed; copy avoids the `check_gui_unavailable_copy` vocabulary (`不可用`, `不支持`, etc.).
 * - `PAYLOAD_TOO_LARGE` reuses `AVATAR_IMAGE_RULE` so client-side and daemon-side size refusals
 *   present the same copy; `AVATAR_REVISION_CONFLICT` tells the user the avatar changed and to refresh.
 */
import { ClientError, DomainError, MethodRefusedError, type DispatchState } from '../../../../client';
import { AVATAR_IMAGE_RULE } from './image-bytes';

export const AVATAR_DECLARED_ERROR_TEXT: Readonly<Record<string, string>> = {
  INVALID_ARGUMENT: '参数未通过校验，操作未执行。',
  DAEMON_UNAVAILABLE: '本机服务当前无法读写头像状态，操作未完成。请稍后重试。',
  AGENT_NOT_FOUND: '未找到该 Agent，头像操作未完成。',
  CALLER_NOT_AUTHORIZED: '当前身份无权修改该头像，操作未执行。',
  AVATAR_REVISION_CONFLICT: '头像已被改过，保存未完成。请刷新后重新确认。',
  AVATAR_SUBJECT_FORBIDDEN: '当前身份不能修改这个主体的头像，操作未执行。',
  IMAGE_NOT_FOUND: '未找到该头像图片，操作未完成。请重新上传图片。',
  PAYLOAD_TOO_LARGE: AVATAR_IMAGE_RULE,
  UPLOAD_NOT_FOUND: '未找到该上传任务或已过期，上传未完成。请重新上传。',
  UPLOAD_OFFSET_MISMATCH: '上传分块偏移不一致，上传未完成。请重试。',
  UPLOAD_DIGEST_MISMATCH: '上传内容校验不一致，上传未完成。请重新上传。',
  AVATAR_IMAGE_INVALID: '图片文件格式无效，上传未完成。请换一张 JPG / PNG 图片。',
  METHOD_NOT_FOUND: '当前 daemon 没有启用该操作，请求未执行。',
};

const TRANSPORT_ERROR_TEXT: Readonly<Record<string, string>> = {
  REQUEST_ABORTED: '请求已取消，未完成。',
  HTTP_UNAUTHORIZED: '当前身份无权执行该操作。',
  HTTP_FORBIDDEN: '当前身份无权执行该操作。',
  CATALOG_DRIFT: '服务目录已变化，请求被拒绝；请刷新后重试。',
};

const UNKNOWN_OUTCOME_TEXT =
  '请求已发出但结果未知；不会自动重试，请刷新确认当前头像状态。';

function projectKnownError(
  code: string,
  dispatch: DispatchState,
  isDomain: boolean,
): { readonly text: string; readonly dispatch: DispatchState } {
  if (dispatch === 'unknown') {
    return { text: UNKNOWN_OUTCOME_TEXT, dispatch: 'unknown' };
  }
  if (code === 'INVALID_ARGUMENT' && dispatch === 'not-dispatched') {
    return { text: '参数未通过校验，请求未发送。', dispatch };
  }
  const declared = AVATAR_DECLARED_ERROR_TEXT[code];
  if (declared !== undefined) {
    return { text: declared, dispatch };
  }
  if (!isDomain) {
    const transport = TRANSPORT_ERROR_TEXT[code];
    if (transport !== undefined) {
      return { text: transport, dispatch };
    }
  }
  return { text: `操作未完成（${code}）。`, dispatch };
}

/** Project one `avatar.*` failure into honest UI copy without echoing raw diagnostics. */
export function avatarFailureMessage(
  error: unknown,
): { readonly text: string; readonly dispatch: DispatchState } {
  if (error instanceof MethodRefusedError) {
    return projectKnownError(error.code, error.dispatch, false);
  }
  if (error instanceof ClientError) {
    return projectKnownError(error.code, error.dispatch, error instanceof DomainError);
  }
  return { text: UNKNOWN_OUTCOME_TEXT, dispatch: 'unknown' };
}
