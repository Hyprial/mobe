/**
 * Decision record (GUI rework P1 layer F, 2026-12-09; P1-plan §1.16):
 * - A person has no 「编辑」 (D5). The organisation pill is drawn by whoever the shell registers; rows and the
 *   status line render only when they carry data.
 */
import './panels.css';
import { Avatar } from '../../../../components/avatar';
import { Button, ListRow } from '../../../../components/primitives';
import { ObjectOrgPill, ObjectPanelFrame } from '../../../../components/shell';
import { isCanonicalUserUri } from '../../../../lib/user-address';
import { useMemberChat, useOrgDomain, useViewedOrgDetail, type OrgEntryShell } from '../../../org';
import type { PersonPanelModel } from './group-panel-model';

interface Props {
  readonly model: PersonPanelModel;
  readonly chatShell?: OrgEntryShell;
  readonly actions: { readonly onClose: () => void };
}

function ProfileChat({ shell, userId, close }: { shell: OrgEntryShell; userId: string; close: () => void }) {
  const { snapshot } = useOrgDomain();
  const viewed = useViewedOrgDetail(shell, undefined);
  const open = useMemberChat(shell, viewed, true);
  const orgId = viewed.viewedId;
  const active = snapshot.orgs?.some(org => org.id === orgId && org.lifecycle === 'active');
  const person = orgId && active && snapshot.status === 'ready' && !viewed.detailError
    ? snapshot.details[orgId]?.people?.find(row => row.account === userId) : undefined;
  if (person?.isMe) return null;
  const target = person?.chatTargetId;
  if (!isCanonicalUserUri(target)) return <p role="status">成员身份尚未核验，暂时无法私聊。</p>;
  return <Button size="sm" onClick={() => { close(); open(target); }}>发消息</Button>;
}

export function PersonPanel({ model, actions, chatShell }: Props) {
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
      {chatShell && <ProfileChat shell={chatShell} userId={model.userId} close={actions.onClose} />}
      {model.rows.length > 0 && <div className="chat-panel__content">
        {model.rows.map(row => <ListRow key={row.label} title={row.label} subtitle={row.value} />)}
      </div>}
    </ObjectPanelFrame>
  );
}
