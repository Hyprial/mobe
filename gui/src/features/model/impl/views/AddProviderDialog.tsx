/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; P1 provider intent fix, 2026-12-12; ppx-p4-view, 2026-12-12):
 * - The key field is uncontrolled: `type=password`, `autocomplete=new-password`, `spellcheck=false`. Submitting
 *   hands the controller a `take` that reads the value and clears the field before anything is sent; switching
 *   tabs, going back, closing or unmounting also clears the field so a key is never retained.
 * - The ambiguous keep-existing checkbox is removed. An existing-row target pins the provider name (`readOnly`)
 *   and states that existing keys stay; a create-only or manually typed existing target explains its behavior
 *   explicitly before submission.
 * - The tabs show only the methods whose ports exist.
 */
import { useEffect, useId, useRef } from 'react';
import { Dialog, Field, Tabs, type DialogAction } from '../../../../components/primitives';
import { PAGE_COPY } from '../provider-copy';
import type { AddDialogModel, AddMethod } from '../provider-keys-view-model';
import type { ProviderKeysActions } from '../use-provider-keys-controller';
import type { UserProviderCatalogResult } from '../../../../client/generated/types';

export interface AddProviderDialogProps {
  readonly directory?: boolean;
  readonly preset?: NonNullable<UserProviderCatalogResult['directory']>['presets'][number];
  readonly model: AddDialogModel;
  readonly actions: ProviderKeysActions;
  readonly onBack?: () => void;
}

export function AddProviderDialog({ model, actions, onBack, preset, directory }: AddProviderDialogProps) {
  const id = useId();
  const keyRef = useRef<HTMLInputElement>(null);
  const clearKey = () => {
    if (keyRef.current) keyRef.current.value = '';
  };
  useEffect(() => clearKey, []);
  const take = () => {
    const field = keyRef.current;
    if (!field) return '';
    const value = field.value;
    field.value = '';
    return value;
  };
  const handleClose = () => {
    clearKey();
    actions.onCloseDialog();
  };
  const handleBack = () => {
    clearKey();
    onBack?.();
  };
  const handleMethodChange = (method: AddMethod) => {
    clearKey();
    actions.onChangeAdd({ method });
  };
  const methods: { id: AddMethod; label: string }[] = [
    ...(model.canImportKey ? [{ id: 'api-key' as const, label: 'API Key' }] : []),
    ...(model.canLogin ? [{ id: 'subscription' as const, label: '订阅账号' }] : []),
  ];
  const submit: DialogAction = model.method === 'api-key'
    ? { label: '保存 Key', onClick: () => actions.onSubmitKey?.(take), variant: 'primary', loading: model.busy }
    : { label: '开始登录', onClick: () => actions.onBeginLogin?.(), variant: 'primary', loading: model.busy };
  const dialogActions: DialogAction[] = [
    ...(onBack ? [{ label: '返回', onClick: handleBack, variant: 'secondary' as const, disabled: model.busy }] : []),
    { label: '取消', onClick: handleClose, variant: 'secondary', disabled: model.busy },
    submit,
  ];
  const keyHint = model.pinned
    ? PAGE_COPY.appendKeyHint
    : model.keyMode === 'append'
      ? PAGE_COPY.existingProviderKeyHint
      : PAGE_COPY.createProviderKeyHint;
  return (
    <Dialog
      open
      title={preset?.name ?? (directory ? model.method === 'subscription' ? '登录订阅账号' : '添加供应商' : '添加 provider')}
      onClose={handleClose}
      closeOnBackdrop={false}
      actions={dialogActions}
    >
      <form
        className="model-add"
        onSubmit={(event) => {
          event.preventDefault();
          submit.onClick();
        }}
      >
        <Tabs label="添加方式" value={model.method} items={methods} onChange={handleMethodChange} />
        <Field
          label={directory ? '供应商 ID' : 'Provider 名'}
          htmlFor={`${id}-provider`}
          hint={directory ? (model.pinned ? '为已有供应商添加凭据。' : '使用本机 Magpie 中的供应商 ID。')
            : model.pinned ? PAGE_COPY.pinnedProviderHint : PAGE_COPY.providerNameHint}
        >
          <input
            id={`${id}-provider`}
            className="ui-input"
            value={model.provider}
            readOnly={model.pinned}
            autoComplete="off"
            spellCheck={false}
            disabled={model.busy}
            onChange={(event) => actions.onChangeAdd({ provider: event.target.value })}
          />
        </Field>
        {model.method === 'api-key' ? (
          <>
            <Field label={directory ? 'API 密钥' : 'Key'} htmlFor={`${id}-key`}>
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
            <p className="model-add__hint">{keyHint}</p>
          </>
        ) : (
          <>
            <p className="model-add__hint">{PAGE_COPY.subscriptionHint}</p>
            {directory && (
              <p className="model-add__hint">如需通过 setup-token 登录、导入或导出账号，请在 Magpie 中操作。</p>
            )}
          </>
        )}
        {model.error ? <p className="model-dialog__error" role="alert">{model.error}</p> : null}
      </form>
    </Dialog>
  );
}
