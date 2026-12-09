/**
 * Decision record (GUI rework P4 layer C, 2026-12-09):
 * - Pure modal dialog for adding a platform integration via onboarding
 *   (adapter.onboard.*) or existing-app registration (adapter.register).
 * - Mode selection is rendered only when both actions.onBeginAdd and
 *   actions.onRegister exist; App Secret is an uncontrolled password field
 *   (`autocomplete=new-password`, `spellcheck=false`); submitting hands
 *   onRegister a take that reads the value and clears the field, so the
 *   secret never enters React state and a failure asks for it again.
 * - Review 2026-12-09: the mode radios sit in a radiogroup named 添加方式 whose id is the
 *   field label's target, so the label points at a real element.
 */
import { useRef, type FormEvent } from 'react';
import { Button, Dialog, Field, Select } from '../../../../components/primitives';
import { PLATFORM_PROVIDERS, type PlatformProvider } from '../../platform-integrations-api';
import type { AddPlatformModel, PlatformsActions } from '../platforms-view-model';
import { OperationProgress } from './OperationProgress';

export interface AddPlatformDialogProps {
  readonly dialog: AddPlatformModel | null;
  readonly busy: string | null;
  readonly actions: PlatformsActions;
}

/** Modal form for onboarding a new platform app or registering an existing app. */
export function AddPlatformDialog({ dialog, busy, actions }: AddPlatformDialogProps) {
  const formRef = useRef<HTMLFormElement>(null);
  const secretRef = useRef<HTMLInputElement>(null);
  const takeSecret = () => {
    const field = secretRef.current;
    if (!field) return '';
    const value = field.value;
    field.value = '';
    return value;
  };

  if (!dialog) return null;

  const canOnboard = actions.onBeginAdd !== undefined;
  const canRegister = actions.onRegister !== undefined;
  const locked = busy !== null || dialog.active;
  const submitDisabled = busy !== null
    || dialog.registrationUnknown
    || !dialog.name.trim()
    || (dialog.mode === 'create'
      ? !canOnboard || dialog.readPending || dialog.readFailed
      : !canRegister || !dialog.appId.trim());

  function handleSubmit(event: FormEvent): void {
    event.preventDefault();
    if (!dialog) return;
    if (dialog.mode === 'create') actions.onBeginAdd?.();
    else actions.onRegister?.(takeSecret);
  }

  return (
    <Dialog
      open
      title="添加平台接入"
      onClose={actions.onCloseDialog}
      actions={[
        {
          label: dialog.active ? '关闭' : '取消',
          variant: 'secondary',
          disabled: busy?.startsWith('add'),
          onClick: actions.onCloseDialog,
        },
        ...(!dialog.active ? [{
          label: '开始添加',
          variant: 'primary' as const,
          loading: dialog.submitting,
          disabled: submitDisabled,
          onClick: () => formRef.current?.requestSubmit(),
        }] : []),
      ]}
    >
      <form ref={formRef} className="platforms-add-form" onSubmit={handleSubmit}>
        <Field label="平台" htmlFor="platform-add-provider">
          <Select
            id="platform-add-provider"
            value={dialog.platform}
            options={PLATFORM_PROVIDERS.map((item) => ({
              value: item.id,
              label: item.label,
            }))}
            onValueChange={(value) => actions.onChangeAddPlatform(value as PlatformProvider)}
            disabled={locked}
          />
        </Field>

        {canOnboard && canRegister && (
          <Field label="添加方式" htmlFor="platform-add-mode">
            <div id="platform-add-mode" className="platforms-add-mode" role="radiogroup" aria-label="添加方式">
              <label>
                <input
                  type="radio"
                  name="platform-add-mode"
                  checked={dialog.mode === 'create'}
                  disabled={locked}
                  onChange={() => actions.onChangeAddMode('create')}
                />
                创建新应用
              </label>
              <label>
                <input
                  type="radio"
                  name="platform-add-mode"
                  checked={dialog.mode === 'adopt'}
                  disabled={locked}
                  onChange={() => actions.onChangeAddMode('adopt')}
                />
                使用已有应用
              </label>
            </div>
          </Field>
        )}

        <Field label="名称" htmlFor="platform-add-name">
          <input
            id="platform-add-name"
            value={dialog.name}
            disabled={locked}
            onChange={(event) => actions.onChangeAddName(event.target.value)}
          />
        </Field>

        {dialog.mode === 'adopt' && (
          <>
            <Field label="App ID" htmlFor="platform-add-app-id">
              <input
                id="platform-add-app-id"
                value={dialog.appId}
                disabled={locked}
                onChange={(event) => actions.onChangeAddAppId(event.target.value)}
              />
            </Field>
            <Field label="App Secret" htmlFor="platform-add-secret">
              <input
                id="platform-add-secret"
                ref={secretRef}
                type="password"
                autoComplete="new-password"
                spellCheck={false}
                disabled={locked}
              />
            </Field>
          </>
        )}

        {dialog.error && <p className="platforms-error" role="alert">{dialog.error}</p>}

        {dialog.mode === 'create' && dialog.readFailed && (
          <Button
            type="button"
            variant="secondary"
            disabled={busy !== null || dialog.readPending}
            onClick={actions.onRetryAddRead}
          >
            重新读取添加记录
          </Button>
        )}

        {dialog.operation && (
          <OperationProgress
            operation={dialog.operation}
            busy={busy !== null}
            onRefresh={actions.onPollAdd}
            onCancel={actions.onCancelAdd && dialog.operation.operationId ? actions.onCancelAdd : undefined}
          />
        )}

        {dialog.operation?.remoteOutcomeUnknown && dialog.operation.status === 'cancelled' && (
          <p role="status">已停止等待；已创建的应用需在飞书中处理。</p>
        )}
      </form>
    </Dialog>
  );
}
