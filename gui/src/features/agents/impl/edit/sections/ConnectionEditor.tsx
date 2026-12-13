/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.3, owner decision #8):
 * - One connection in a dialog: from (a harness member), when (user / done / ask with their Chinese labels), to
 *   (an adapter member for `user`, another harness member for `done` / `ask`), and the route when the target is an
 *   adapter and its routes are known.
 * - The options only filter by role; whether the cell is valid is decided by the daemon on publish.
 */
import { useId } from 'react';
import { Dialog, Select } from '../../../../../components/primitives';
import { CONNECTION_LABEL } from '../cell-diff';
import type { AgentEditActions, AgentEditEditor, ConnectionTrigger } from '../agent-edit-view-model';

type ConnectionEditorModel = Extract<AgentEditEditor, { kind: 'connection' }>;

export interface ConnectionEditorProps {
  readonly editor: ConnectionEditorModel;
  readonly actions: Pick<AgentEditActions, 'onEditConnection' | 'onRemoveConnection' | 'onCloseEditor'>;
}

const TRIGGERS: readonly ConnectionTrigger[] = ['user', 'done', 'ask'];

function options(values: readonly string[]) {
  return values.map((value) => ({ value, label: value }));
}

export function ConnectionEditor({ editor, actions }: ConnectionEditorProps) {
  const id = useId();
  const { onEditConnection, onRemoveConnection } = actions;
  if (!onEditConnection || !onRemoveConnection) return null;
  const edit = (change: Parameters<typeof onEditConnection>[1]) => onEditConnection(editor.index, change);
  return (
    <Dialog
      open
      title="连接"
      onClose={actions.onCloseEditor}
      actions={[
        { label: '删除连接', variant: 'danger', onClick: () => onRemoveConnection(editor.index) },
        { label: '完成', variant: 'primary', onClick: actions.onCloseEditor },
      ]}
    >
      <div className="agent-edit__editor">
        <label className="agent-edit__label" htmlFor={`${id}-from`}>从</label>
        <Select id={`${id}-from`} value={editor.from} options={options(editor.fromOptions)} onValueChange={(from) => edit({ from })} />
        <label className="agent-edit__label" htmlFor={`${id}-on`}>什么时候</label>
        <Select
          id={`${id}-on`}
          value={editor.on}
          options={TRIGGERS.map((trigger) => ({
            value: trigger,
            label: CONNECTION_LABEL[trigger] ?? trigger,
            disabled: editor.disabledTriggers.includes(trigger),
          }))}
          onValueChange={(on) => edit({ on: on as ConnectionTrigger })}
        />
        <label className="agent-edit__label" htmlFor={`${id}-to`}>到</label>
        <Select id={`${id}-to`} value={editor.to} options={options(editor.toOptions)} onValueChange={(to) => edit({ to })} />
        {editor.on === 'user' && editor.routes !== null ? (
          <>
            <label className="agent-edit__label" htmlFor={`${id}-route`}>路由</label>
            <Select
              id={`${id}-route`}
              value={editor.route ?? ''}
              options={[{ value: '', label: '默认路由' }, ...options(editor.routes)]}
              onValueChange={(route) => edit({ route: route === '' ? null : route })}
            />
          </>
        ) : null}
      </div>
    </Dialog>
  );
}
