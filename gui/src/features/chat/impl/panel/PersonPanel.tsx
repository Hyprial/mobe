/**
 * Decision record (GUI rework P1 layer F, 2026-12-09; P1-plan §1.16):
 * - A person has no 「编辑」 (D5). The organisation pill is drawn by whoever the shell registers; rows and the
 *   status line render only when they carry data.
 */
import './panels.css';
import { Avatar } from '../../../../components/avatar';
import { ListRow } from '../../../../components/primitives';
import { ObjectOrgPill, ObjectPanelFrame } from '../../../../components/shell';
import type { PersonPanelModel } from './group-panel-model';

interface Props {
  readonly model: PersonPanelModel;
  readonly actions: { readonly onClose: () => void };
}

export function PersonPanel({ model, actions }: Props) {
  return (
    <ObjectPanelFrame title={model.name} onClose={actions.onClose}
      header={<div className="chat-panel__identity">
        <Avatar subject={model.avatar} size={48} decorative />
        <div>
          <h2>{model.name}</h2>
          {model.presence && <span>{model.presence}</span>}
          <ObjectOrgPill subject={{ kind: 'person', userId: model.userId }} />
        </div>
      </div>}>
      {model.rows.length > 0 && <div className="chat-panel__content">
        {model.rows.map(row => <ListRow key={row.label} title={row.label} subtitle={row.value} />)}
      </div>}
    </ObjectPanelFrame>
  );
}
