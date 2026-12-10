/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; provider-settings.md v4.1 §4):
 * - The key field is uncontrolled: `type=password`, `autocomplete=new-password`, `spellcheck=false`. Submitting
 *   hands the controller a `take` that reads the value and clears the field before anything is sent; the field
 *   is never refilled, so a failure asks for the key again.
 * - The tabs show only the methods whose ports exist.
 */
import { useId, useRef } from 'react';
import { Dialog, Field, Tabs, type DialogAction } from '../../../../components/primitives';
import type { AddDialogModel, AddMethod } from '../provider-keys-view-model';
import type { ProviderKeysActions } from '../use-provider-keys-controller';

export interface AddProviderDialogProps {
  readonly model: AddDialogModel;
  readonly actions: ProviderKeysActions;
}

export function AddProviderDialog({ model, actions }: AddProviderDialogProps) {
  const id = useId();
  const keyRef = useRef<HTMLInputElement>(null);
  const take = () => {
    const field = keyRef.current;
    if (!field) return '';
    const value = field.value;
    field.value = '';
    return value;
  };
  const methods: { id: AddMethod; label: string }[] = [
    ...(model.canImportKey ? [{ id: 'api-key' as const, label: 'API Key' }] : []),
    ...(model.canLogin ? [{ id: 'subscription' as const, label: '订阅账号' }] : []),
  ];
  const submit: DialogAction = model.method === 'api-key'
    ? { label: '保存 Key', onClick: () => actions.onSubmitKey?.(take), variant: 'primary', loading: model.busy }
    : { label: '开始登录', onClick: () => actions.onBeginLogin?.(), variant: 'primary', loading: model.busy };
  return (
    <Dialog
      open
      title="添加 provider"
      onClose={actions.onCloseDialog}
      closeOnBackdrop={false}
      actions={[{ label: '取消', onClick: actions.onCloseDialog, variant: 'secondary', disabled: model.busy }, submit]}
    >
      <form
        className="model-add"
        onSubmit={(event) => {
          event.preventDefault();
          submit.onClick();
        }}
      >
        <Tabs label="添加方式" value={model.method} items={methods} onChange={(method) => actions.onChangeAdd({ method })} />
        <Field label="Provider 名" htmlFor={`${id}-provider`} hint="填本机模型网关里的 provider 名，例如 openai。">
          <input
            id={`${id}-provider`}
            className="ui-input"
            value={model.provider}
            autoComplete="off"
            spellCheck={false}
            disabled={model.busy}
            onChange={(event) => actions.onChangeAdd({ provider: event.target.value })}
          />
        </Field>
        {model.method === 'api-key' ? (
          <>
            <Field label="Key" htmlFor={`${id}-key`}>
              <input
                id={`${id}-key`}
                ref={keyRef}
                className="ui-input"
                type="password"
                autoComplete="new-password"
                spellCheck={false}
                disabled={model.busy}
              />
            </Field>
            <label className="model-add__keep">
              <input
                type="checkbox"
                checked={model.keepExisting}
                disabled={model.busy}
                onChange={(event) => actions.onChangeAdd({ keepExisting: event.target.checked })}
              />
              作为新的一把 Key 添加
            </label>
          </>
        ) : (
          <p className="model-add__hint">下一步会给出验证码和登录网址，在浏览器里完成授权即可。</p>
        )}
        {model.error ? <p className="model-dialog__error" role="alert">{model.error}</p> : null}
      </form>
    </Dialog>
  );
}
