/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.2):
 * - One adapter member in a dialog: which adapter, which default route, and which adapters are taken elsewhere.
 * - Only free adapters and the one this member holds are offered. 「默认路由」 means no route is written.
 * - The route picker appears only when `adapter.routes.list` backs it and the adapter's routes are known.
 */
import { useId } from 'react';
import { Dialog, Select } from '../../../../../components/primitives';
import type { AgentEditActions, AgentEditEditor } from '../agent-edit-view-model';

type AdapterEditor = Extract<AgentEditEditor, { kind: 'adapter' }>;

export interface AdapterMemberEditorProps {
  readonly editor: AdapterEditor;
  readonly actions: Pick<AgentEditActions, 'onSetAdapter' | 'onSetRoute' | 'onRemoveMember' | 'onCloseEditor'>;
}

export function AdapterMemberEditor({ editor, actions }: AdapterMemberEditorProps) {
  const id = useId();
  const { onSetAdapter, onRemoveMember, onSetRoute: setRoute } = actions;
  if (!onSetAdapter || !onRemoveMember) return null;
  return (
    <Dialog
      open
      title={`平台接入 ${editor.ref}`}
      onClose={actions.onCloseEditor}
      actions={[
        { label: '移除成员', variant: 'danger', onClick: () => onRemoveMember(editor.ref) },
        { label: '完成', variant: 'primary', onClick: actions.onCloseEditor },
      ]}
    >
      <div className="agent-edit__editor">
        <label className="agent-edit__label" htmlFor={`${id}-adapter`}>接入</label>
        {editor.candidates.length > 0 ? (
          <Select
            id={`${id}-adapter`}
            value={editor.adapterId ?? ''}
            options={editor.candidates.map((candidate) => ({ value: candidate.adapterId, label: candidate.name }))}
            onValueChange={(value) => onSetAdapter(editor.ref, value)}
          />
        ) : (
          <output id={`${id}-adapter`} className="agent-edit__value">没有空闲的平台接入</output>
        )}
        {setRoute && editor.routes !== null ? (
          <>
            <label className="agent-edit__label" htmlFor={`${id}-route`}>默认路由</label>
            <Select
              id={`${id}-route`}
              value={editor.route ?? ''}
              options={[{ value: '', label: '默认路由' }, ...editor.routes.map((route) => ({ value: route, label: route }))]}
              onValueChange={(value) => setRoute(editor.ref, value === '' ? null : value)}
            />
          </>
        ) : null}
        <section className="agent-edit__group" aria-labelledby={`${id}-occupied`}>
          <h3 id={`${id}-occupied`} className="agent-edit__group-title">已被占用</h3>
          {editor.occupied.length === 0 ? (
            <p className="agent-edit__empty">无</p>
          ) : (
            <dl className="agent-edit__facts">
              {editor.occupied.map((row) => (
                <div key={row.adapterId}>
                  <dt>{row.name}</dt>
                  <dd>{row.holder}</dd>
                </div>
              ))}
            </dl>
          )}
        </section>
      </div>
    </Dialog>
  );
}
