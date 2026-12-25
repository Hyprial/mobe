/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.2, §3.4, §4.1-2):
 * - One harness member in a dialog: harness, model, and a read-only runtime block (state and allow / deny counts).
 * - A selection changes only the member draft until the existing binding workflow publishes it.
 * - Permission rules are shown, never edited. A null deny count is left out: those rules may not apply. The owner's user agent cannot remove or change its harness members.
 */
import { useId } from 'react';
import { Dialog, Notice, Select, type DialogAction } from '../../../../../components/primitives';
import { ModelPicker } from '../model/ModelPicker';
import {
  HARNESS_KINDS,
  RUNTIME_LABEL,
  harnessKindLabel,
  type AgentEditActions,
  type AgentEditEditor,
} from '../agent-edit-view-model';

type HarnessEditor = Extract<AgentEditEditor, { kind: 'harness' }>;

export interface HarnessMemberEditorProps {
  readonly editor: HarnessEditor;
  readonly readOnlyStructure: boolean;
  readonly actions: Pick<AgentEditActions, 'onSetHarnessKind' | 'onSetModel' | 'onRemoveMember' | 'onCloseEditor' | 'readModelChoices' | 'providerTools' | 'onOpenDevice'>;
}

function ruleText(allow: number, deny: number | null): string {
  if (deny === null) return allow === 0 ? 'allow 未声明' : `allow ${allow} 条`;
  if (allow === 0 && deny === 0) return 'allow / deny 未声明';
  return `allow ${allow} 条 · deny ${deny} 条`;
}

export function HarnessMemberEditor({ editor, readOnlyStructure, actions }: HarnessMemberEditorProps) {
  const id = useId();
  const setKind = readOnlyStructure ? undefined : actions.onSetHarnessKind;
  const setModel = readOnlyStructure ? undefined : actions.onSetModel;
  const harness = HARNESS_KINDS.find((item) => item.id === editor.harness)?.id ?? '';
  const remove = readOnlyStructure ? undefined : actions.onRemoveMember;
  const dialogActions: DialogAction[] = [
    ...(remove ? [{ label: '移除成员', variant: 'danger' as const, onClick: () => remove(editor.ref) }] : []),
    { label: '完成', variant: 'primary', onClick: actions.onCloseEditor },
  ];
  return (
    <Dialog
      open
      title={editor.displayName}
      description="一个 harness 成员是一个 AI 宿主进程。模型来自网关里已登录的 provider；mobe 不保存 Key。"
      onClose={actions.onCloseEditor}
      actions={dialogActions}
    >
      <div className="agent-edit__editor">
        <label className="agent-edit__label" htmlFor={`${id}-kind`}>harness</label>
        {setKind ? (
          <Select
            id={`${id}-kind`}
            value={harness}
            options={[
              ...(harness === '' ? [{ value: '', label: '选择 harness', disabled: true }] : []),
              ...HARNESS_KINDS.map((item) => ({ value: item.id, label: item.label })),
            ]}
            onValueChange={(value) => setKind(editor.ref, value)}
          />
        ) : (
          <output id={`${id}-kind`} className="agent-edit__value">{harnessKindLabel(editor.harness)}</output>
        )}
        {setModel && harness ? (
          <ModelPicker
            key={`${editor.ref}:${harness}`}
            harness={harness}
            current={editor.model ?? ''}
            read={actions.readModelChoices}
            tools={actions.providerTools}
            onPick={(value) => setModel(editor.ref, value)}
            onConfigure={actions.onOpenDevice}
          />
        ) : (
          <>
            <label className="agent-edit__label" htmlFor={`${id}-model`}>模型</label>
            <output id={`${id}-model`} className="agent-edit__value">{editor.model ?? '未选模型'}</output>
          </>
        )}
        {editor.activeModel && setModel ? (
          <p className="agent-edit__note">{`当前绑定 · ${harnessKindLabel(editor.activeModel.harness)} · ${editor.activeModel.model}`}</p>
        ) : null}
        {editor.modelSaveBlocked ? <Notice tone="warning" role="status">{editor.modelSaveBlocked}</Notice> : null}
        {editor.waiting ? (
          <Notice tone="warning" role="status">
            {editor.attachCommand
              ? <>{editor.waiting}。请在运行它的电脑上执行 <code>{editor.attachCommand}</code></>
              : `${editor.waiting}。`}
          </Notice>
        ) : null}
        {editor.restartNote ? <Notice tone="warning" role="status">{`${editor.restartNote}。`}</Notice> : null}
        <dl className="agent-edit__facts">
          <div>
            <dt>状态</dt>
            <dd>{RUNTIME_LABEL[editor.runtime]}{editor.lastError ? ` · ${editor.lastError}` : ''}</dd>
          </div>
          {editor.attachCommand ? (
            <div>
              <dt>在终端打开</dt>
              <dd><code>{editor.attachCommand}</code></dd>
            </div>
          ) : null}
          <div>
            <dt>权限规则</dt>
            <dd>{ruleText(editor.allow, editor.deny)}</dd>
          </div>
        </dl>
      </div>
    </Dialog>
  );
}
