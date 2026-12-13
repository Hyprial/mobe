/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; provider-settings.md v4.1 §4; ppx-v1, 2026-12-12):
 * - Removal is confirmed in a danger dialog that states the impact first. A conflict stays inline and the dialog
 *   stays open; a vanished target closes it and refreshes the list (the controller decides).
 * - Displays the clicked row's safe masked label (or masks the credential ID directly) so identifying IDs never
 *   leak in confirmation while the untouched raw target ID is still submitted to the daemon on confirm.
 */
import { ConfirmDialog } from '../../../../components/primitives';
import type { RemoveDialogModel } from '../provider-keys-view-model';
import type { ProviderKeysActions } from '../use-provider-keys-controller';
import { maskCredentialLabel } from './provider-screen/provider-mask';

export interface RemoveCredentialDialogProps {
  readonly model: RemoveDialogModel;
  readonly actions: ProviderKeysActions;
  readonly displayLabel?: string;
}

export function RemoveCredentialDialog({ model, actions, displayLabel }: RemoveCredentialDialogProps) {
  const label = model.credential.kind === 'account' ? '退出账号' : '删除 Key';
  const target = model.credential.kind === 'account' ? '订阅账号' : 'Key';
  const shownId = displayLabel ?? maskCredentialLabel(model.credential.id, model.credential.kind, 0).label;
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
            {model.provider} 的{target} <code>{shownId}</code>
          </p>
          {model.impact ? <p className="model-remove__impact">{model.impact}</p> : null}
          {model.error ? <p className="model-dialog__error" role="alert">{model.error}</p> : null}
        </div>
      )}
    />
  );
}
