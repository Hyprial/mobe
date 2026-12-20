/**
 * Decision record (GUI rework P2 layer 5, 2026-12-09; P2-plan §1.7, owner decision #13; issue #1502, 2026-12-20):
 * - 「编辑资料 <名>」 edits the display name, free text; the panel opens it from 「编辑资料」 only when the edit page is
 *   not available, so the name has one entry. The dialog is a pure view: the controller owns the value, the
 *   empty-name toast and the `agent.rename{name: agentId, displayName}` call.
 */
import { useId } from 'react';
import { Dialog, Field } from '../../../../components/primitives';

export interface RenameAgentDialogProps {
  readonly name: string;
  readonly value: string;
  readonly busy: boolean;
  readonly onChange: (value: string) => void;
  readonly onSave: () => void;
  readonly onCancel: () => void;
}

export function RenameAgentDialog({ name, value, busy, onChange, onSave, onCancel }: RenameAgentDialogProps) {
  const id = useId();
  return (
    <Dialog
      open
      title={`编辑资料 ${name}`}
      onClose={() => { if (!busy) onCancel(); }}
      closeOnEscape={!busy}
      actions={[
        { label: '取消', onClick: onCancel, variant: 'secondary', disabled: busy },
        { label: '保存', onClick: onSave, variant: 'primary', loading: busy },
      ]}
    >
      <Field label="名字" htmlFor={id}>
        <input
          id={id}
          type="text"
          autoComplete="off"
          value={value}
          disabled={busy}
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={(event) => { if (event.key === 'Enter' && !busy) onSave(); }}
        />
      </Field>
    </Dialog>
  );
}
