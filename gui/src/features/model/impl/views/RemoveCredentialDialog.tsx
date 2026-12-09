/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; provider-settings.md v4.1 §4):
 * - Removal is confirmed in a danger dialog that states the impact first. A conflict stays inline and the dialog
 *   stays open; a vanished target closes it and refreshes the list (the controller decides).
 */
import { ConfirmDialog } from '../../../../components/primitives';
import type { RemoveDialogModel } from '../provider-keys-view-model';
import type { ProviderKeysActions } from '../use-provider-keys-controller';

export interface RemoveCredentialDialogProps {
  readonly model: RemoveDialogModel;
  readonly actions: ProviderKeysActions;
}

export function RemoveCredentialDialog({ model, actions }: RemoveCredentialDialogProps) {
  const label = model.credential.kind === 'account' ? '退出账号' : '删除 Key';
  const target = model.credential.kind === 'account' ? '订阅账号' : 'Key';
  return (
    <ConfirmDialog
      open
      title={label}
      tone="danger"
      confirmLabel={label}
      busy={model.busy}
      onConfirm={() => actions.onConfirmRemove?.()}
      onCancel={actions.onCloseDialog}
      body={(
        <div className="model-remove">
          <p>
            {model.provider} 的{target} <code>{model.credential.id}</code>
          </p>
          {model.impact ? <p className="model-remove__impact">{model.impact}</p> : null}
          {model.error ? <p className="model-dialog__error" role="alert">{model.error}</p> : null}
        </div>
      )}
    />
  );
}
