/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.2, §3.4, §4.1-2):
 * - One harness member in a dialog: harness, model, and a read-only runtime block (state and allow / deny counts).
 * - The harness picker appears only when the controller backs it; the model is a picker only when the model binding
 *   port gives options, otherwise the current value is shown read-only. The prototype's 「服务商默认」 is gone.
 * - Permission rules are shown, never edited. The owner's user agent cannot remove or change its harness members.
 */
import { useId } from 'react';
import { Dialog, Select, type DialogAction } from '../../../../../components/primitives';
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
  readonly actions: Pick<AgentEditActions, 'onSetHarnessKind' | 'onSetModel' | 'onRemoveMember' | 'onCloseEditor'>;
}

function ruleText(allow: number, deny: number): string {
  if (allow === 0 && deny === 0) return 'allow / deny 未声明';
  return `allow ${allow} 条 · deny ${deny} 条`;
}

export function HarnessMemberEditor({ editor, readOnlyStructure, actions }: HarnessMemberEditorProps) {
  const id = useId();
  const setKind = readOnlyStructure ? undefined : actions.onSetHarnessKind;
  const setModel = readOnlyStructure ? undefined : actions.onSetModel;
  const remove = readOnlyStructure ? undefined : actions.onRemoveMember;
  const dialogActions: DialogAction[] = [
    ...(remove ? [{ label: '移除成员', variant: 'danger' as const, onClick: () => remove(editor.ref) }] : []),
    { label: '完成', variant: 'primary', onClick: actions.onCloseEditor },
  ];
  return (
    <Dialog
      open
      title={`harness 成员 ${editor.ref}`}
      description="一个 harness 成员是一个 AI 宿主进程。模型来自网关里已登录的 provider；mobe 不保存 Key。"
      onClose={actions.onCloseEditor}
      actions={dialogActions}
    >
      <div className="agent-edit__editor">
        <label className="agent-edit__label" htmlFor={`${id}-kind`}>harness</label>
        {setKind ? (
          <Select
            id={`${id}-kind`}
            value={editor.harness ?? ''}
            options={[{ value: '', label: harnessKindLabel(null) }, ...HARNESS_KINDS.map((item) => ({ value: item.id, label: item.label }))]}
            onValueChange={(value) => setKind(editor.ref, value)}
          />
        ) : (
          <output id={`${id}-kind`} className="agent-edit__value">{harnessKindLabel(editor.harness)}</output>
        )}
        <label className="agent-edit__label" htmlFor={`${id}-model`}>模型</label>
        {setModel && editor.models !== null ? (
          <Select
            id={`${id}-model`}
            value={editor.model ?? ''}
            options={editor.models.map((model) => ({ value: model.id, label: model.label }))}
            onValueChange={(value) => setModel(editor.ref, value)}
          />
        ) : (
          <output id={`${id}-model`} className="agent-edit__value">{editor.model ?? '未选模型'}</output>
        )}
        <dl className="agent-edit__facts">
          <div>
            <dt>状态</dt>
            <dd>{RUNTIME_LABEL[editor.runtime]}{editor.lastError ? ` · ${editor.lastError}` : ''}</dd>
          </div>
          <div>
            <dt>权限规则</dt>
            <dd>{ruleText(editor.allow, editor.deny)}</dd>
          </div>
        </dl>
      </div>
    </Dialog>
  );
}
