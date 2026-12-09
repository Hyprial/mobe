/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; provider-settings.md v4.1 §5):
 * - While a login runs the backdrop does nothing and Esc cancels (the controller maps close to cancel).
 * - The code is shown large in a monospace face and read out character by character.
 * - The verification link opens a new window with `noopener noreferrer`; the model offers it only when it is
 *   http(s).
 * - The callback address field is uncontrolled and of type password; submitting reads and clears it.
 * - A canceled login offers 重新开始 / 关闭 like a failed one. The callback form appears only once the login has
 *   left `starting`, so a pasted address always has an operation to go to (critic-509 M2, 2026-12-09).
 */
import { useId, useRef } from 'react';
import { Button, Dialog, Field, type DialogAction } from '../../../../components/primitives';
import { LOGIN_COPY } from '../provider-copy';
import type { LoginDialogModel } from '../provider-keys-view-model';
import type { ProviderKeysActions } from '../use-provider-keys-controller';
import { loginRunning } from '../use-subscription-login';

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
    case 'canceled': return <p className="model-login__status" role="status">{LOGIN_COPY.canceled}</p>;
  }
}

export function SubscriptionLoginDialog({ model, actions }: SubscriptionLoginDialogProps) {
  const id = useId();
  const callbackRef = useRef<HTMLInputElement>(null);
  const running = loginRunning(model.phase);
  const take = () => {
    const field = callbackRef.current;
    if (!field) return '';
    const value = field.value;
    field.value = '';
    return value;
  };
  const buttons: DialogAction[] = running
    ? [{ label: '取消登录', onClick: actions.onCancelLogin, variant: 'secondary' }]
    : model.phase === 'failed' || model.phase === 'canceled'
      ? [
          { label: '关闭', onClick: actions.onCloseDialog, variant: 'secondary' },
          { label: '重新开始', onClick: actions.onRetryLogin, variant: 'primary' },
        ]
      : [{ label: '完成', onClick: actions.onCloseDialog, variant: 'primary' }];
  const showCode = model.userCode !== null && (model.phase === 'waiting' || model.phase === 'stalled');
  return (
    <Dialog open title={`登录 ${model.provider}`} onClose={actions.onCloseDialog} closeOnBackdrop={false} actions={buttons}>
      <div className="model-login">
        {showCode ? (
          <>
            <p
              className="model-login__code"
              data-testid="login-user-code"
              aria-label={`验证码 ${[...(model.userCode ?? '')].join(' ')}`}
            >
              {model.userCode}
            </p>
            <div className="model-login__links">
              <Button variant="secondary" size="sm" onClick={actions.onCopyCode}>复制验证码</Button>
              {model.verificationUrl ? (
                <a className="model-login__open" href={model.verificationUrl} target="_blank" rel="noopener noreferrer">
                  打开登录网址
                </a>
              ) : null}
            </div>
          </>
        ) : null}
        <PhaseText model={model} />
        {model.phase === 'stalled' ? (
          <Button variant="secondary" size="sm" onClick={actions.onRecheckLogin}>重新检查</Button>
        ) : null}
        {running && model.phase !== 'starting' && model.canCallback && actions.onSubmitCallback ? (
          <details className="model-login__callback">
            <summary>{LOGIN_COPY.callbackHelp}</summary>
            <p className="model-login__hint">把浏览器地址栏里的完整地址粘贴到这里。</p>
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
