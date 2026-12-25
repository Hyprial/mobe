/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; P1 provider intent & login fix, 2026-12-12):
 * - While a login runs the backdrop does nothing and Esc cancels (the controller maps close to cancel).
 * - During waiting or stalled, the validated https verification link and the user-code/copy control render
 *   independently, supporting URL-only, code-only, dual and pending flows.
 * - The code is shown large in a monospace face and read out character by character.
 * - The verification link opens a new window with `noopener noreferrer`; the model offers it only when it is
 *   a credential-free https URL.
 * - The callback address field is uncontrolled and of type password; submitting, canceling, closing or unmounting
 *   clears it so callback tokens are never retained.
 * - A canceled login offers 重新开始 / 关闭 like a failed one, and distinguishes local cancel acknowledgment from
 *   a daemon-confirmed canceled state. The callback form appears only once the login has left `starting`, so a
 *   pasted address always has an operation to go to (critic-509 M2, 2026-12-09).
 * - A Claude sign-in takes no pasted address (#2967): the dialog names the command to run on the Magpie computer.
 *   The page only knows the name it started with; the daemon refuses the rest by the agent Magpie reports.
 *   The hint about another computer's browser is hidden too, because that way can no longer be finished.
 */
import { useEffect, useId, useRef } from 'react';
import { Button, Dialog, Field, type DialogAction } from '../../../../components/primitives';
import { LOGIN_COPY } from '../provider-copy';
import type { LoginDialogModel } from '../provider-keys-view-model';
import type { ProviderKeysActions } from '../use-provider-keys-controller';
import { loginRunning } from '../use-subscription-login';
import { providerId } from './SetupChoices';

export interface SubscriptionLoginDialogProps {
  readonly model: LoginDialogModel;
  readonly actions: ProviderKeysActions;
}

function PhaseText({ model }: { readonly model: LoginDialogModel }) {
  switch (model.phase) {
    case 'starting': return <p className="model-login__status">{LOGIN_COPY.starting}</p>;
    case 'installing': return <p className="model-login__status">{LOGIN_COPY.installing}</p>;
    case 'waiting': return <p className="model-login__status">{LOGIN_COPY.waiting}</p>;
    case 'stalled': return <p className="model-login__status" role="alert">{LOGIN_COPY.stalled}</p>;
    case 'done':
    case 'ready': return <p className="model-login__status" role="status">{LOGIN_COPY.done(model.provider)}</p>;
    case 'failed': return <p className="model-login__status" role="alert">{model.error ?? LOGIN_COPY.failed}</p>;
    case 'canceled':
      return (
        <p className="model-login__status" role="status">
          {model.cancelRequested ? LOGIN_COPY.cancelRequested : LOGIN_COPY.canceled}
        </p>
      );
  }
}

export function SubscriptionLoginDialog({ model, actions }: SubscriptionLoginDialogProps) {
  const id = useId();
  const callbackRef = useRef<HTMLInputElement>(null);
  const running = loginRunning(model.phase);
  const clearCallback = () => {
    if (callbackRef.current) callbackRef.current.value = '';
  };
  useEffect(() => clearCallback, []);
  const take = () => {
    const field = callbackRef.current;
    if (!field) return '';
    const value = field.value;
    field.value = '';
    return value;
  };
  const handleClose = () => {
    clearCallback();
    actions.onCloseDialog();
  };
  const handleCancel = () => {
    clearCallback();
    actions.onCancelLogin();
  };
  const buttons: DialogAction[] = running
    ? [{ label: '取消登录', onClick: handleCancel, variant: 'secondary' }]
    : model.phase === 'failed' || model.phase === 'canceled'
      ? [
          { label: '关闭', onClick: handleClose, variant: 'secondary' },
          { label: '重新开始', onClick: actions.onRetryLogin, variant: 'primary' },
        ]
      : [{ label: '完成', onClick: handleClose, variant: 'primary' }];
  const active = model.phase === 'waiting' || model.phase === 'stalled';
  const showCode = active && model.userCode !== null;
  const showLink = active && model.verificationUrl !== null;
  const claude = providerId(model.provider) === 'claude';
  return (
    <Dialog open title={`登录 ${model.provider}`} onClose={handleClose} closeOnBackdrop={false} actions={buttons}>
      <div className="model-login">
        {showCode ? (
          <p
            className="model-login__code"
            data-testid="login-user-code"
            aria-label={`验证码 ${[...(model.userCode ?? '')].join(' ')}`}
          >
            {model.userCode}
          </p>
        ) : null}
        {showCode || showLink ? (
          <div className="model-login__links">
            {showCode ? (
              <Button variant="secondary" size="sm" onClick={actions.onCopyCode}>复制验证码</Button>
            ) : null}
            {showLink ? (
              <a className="model-login__open" href={model.verificationUrl ?? undefined} target="_blank" rel="noopener noreferrer">
                打开登录网址
              </a>
            ) : null}
          </div>
        ) : null}
        {showLink && !claude && (
          <details className="model-login__callback">
            <summary>在另一台电脑上登录…</summary>
            <p>把上方的登录链接复制到另一台电脑的浏览器。完成授权后，回到这里核对登录状态。</p>
          </details>
        )}
        <PhaseText model={model} />
        {model.phase === 'stalled' ? (
          <Button variant="secondary" size="sm" onClick={actions.onRecheckLogin}>重新检查</Button>
        ) : null}
        {running && model.phase !== 'starting' && claude ? (
          <>
            <p className="model-login__hint">{LOGIN_COPY.claudeLocal}</p>
            <code>{LOGIN_COPY.claudeCommand}</code>
          </>
        ) : null}
        {running && model.phase !== 'starting' && !claude && model.canCallback && actions.onSubmitCallback ? (
          <details className="model-login__callback">
            <summary>{LOGIN_COPY.callbackHelp}</summary>
            <p className="model-login__hint">把浏览器地址栏里的完整地址粘贴到这里。</p>
            <p className="model-login__hint">{LOGIN_COPY.callbackPrivacy}</p>
            <Field label="回调地址" htmlFor={`${id}-callback`} error={model.callbackError ?? undefined}>
              <input
                id={`${id}-callback`}
                ref={callbackRef}
                className="ui-input"
                type="password"
                autoComplete="off"
                spellCheck={false}
                disabled={model.callbackBusy}
              />
            </Field>
            <Button
              variant="secondary"
              size="sm"
              loading={model.callbackBusy}
              onClick={() => actions.onSubmitCallback?.(take)}
            >
              提交回调地址
            </Button>
          </details>
        ) : null}
      </div>
    </Dialog>
  );
}
