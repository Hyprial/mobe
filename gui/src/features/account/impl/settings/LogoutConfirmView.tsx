/**
 * Decision record (GUI rework P4 layer D, 2026-12-09; P4-plan §1.3; owner item 30):
 * - The one 退出本机登录 confirmation, mounted in the shell's `logout-confirm` modal host and opened from both the
 *   account menu and the 账号与登录 page. The body keeps F's wording until the auth.logout behaviour is measured.
 * - A failure stays in the dialog with its reason; an unconfirmed earlier logout blocks a new one and says why.
 */
import { ConfirmDialog, Notice } from '../../../../components/primitives';
import type { LogoutConfirmActions, LogoutConfirmModel } from './use-user-settings-controller';

export interface LogoutConfirmViewProps {
  readonly model: LogoutConfirmModel;
  readonly actions: LogoutConfirmActions;
}

export const LOGOUT_BODY = '退出后本机的 daemon 继续运行，Agent 不受影响；再次登录要用同一个账号。';

export function LogoutConfirmView({ model, actions }: LogoutConfirmViewProps) {
  return (
    <ConfirmDialog
      open
      title="退出本机登录"
      body={(
        <>
          <p>{LOGOUT_BODY}</p>
          {model.blocked ? <Notice tone="warning" role="status">{model.blocked}</Notice> : null}
          {model.error ? <Notice tone="danger" role="alert">{model.error}</Notice> : null}
        </>
      )}
      confirmLabel="退出登录"
      cancelLabel="取消"
      tone="danger"
      busy={model.busy}
      confirmDisabled={!model.busy && !model.canConfirm}
      onConfirm={actions.onConfirm}
      onCancel={actions.onCancel}
    />
  );
}
