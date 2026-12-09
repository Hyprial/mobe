/*
 * Decision record (GUI rework P3 layer C, 2026-12-09; P3-plan §1.4 成员名册):
 * - The member sheet shows the role read-only (no role method, owner #17) and the member's devices; devices that
 *   the network read did not give read 状态未确认. 移出组织 appears only when the controller offers it.
 * - On a narrow screen the sheet covers the page; its close control returns to the roster.
 */
import { Avatar } from '../../../../components/avatar';
import { Button, IconButton } from '../../../../components/primitives';
import { ORG_COPY } from '../domain/copy';
import type { PersonRow } from '../overview/org-overview-view-model';
import type { ResolvedAvatar } from '../../../avatar';
import type { MemberSheetModel } from './org-manage-view-model';
import { SUB_SEAT_NOTE } from '../dialogs/RemoveMemberDialog';

export function MemberSheet({ sheet, avatar, onClose, onRemove }: {
  readonly sheet: MemberSheetModel;
  readonly avatar: ResolvedAvatar | undefined;
  readonly onClose: () => void;
  readonly onRemove?: (person: PersonRow) => void;
}) {
  const { person } = sheet;
  return (
    <aside className="org-manage__sheet" aria-label={`成员 ${person.name}`}>
      <header className="org-manage__sheet-head">
        <Avatar subject={{ kind: 'person', name: person.name, look: avatar?.look ?? null, image: avatar?.image ?? null }} size={40} decorative />
        <h2 className="org-manage__sheet-title">{person.isMe ? `${person.name}（我）` : person.name}</h2>
        <IconButton icon="x" label="返回名册" onClick={onClose} />
      </header>
      <dl className="org-manage__facts">
        <div>
          <dt>角色</dt>
          <dd>{sheet.role}</dd>
        </div>
        <div>
          <dt>设备</dt>
          <dd>
            {sheet.devices === null ? ORG_COPY.unknown : sheet.devices.length === 0 ? '没有设备' : (
              <ul className="org-manage__devices">
                {sheet.devices.map((device) => <li key={device.id}>{device.label}</li>)}
              </ul>
            )}
          </dd>
        </div>
      </dl>
      {onRemove ? (
        <div className="org-manage__sheet-actions">
          {sheet.subSeat ? <p className="org-manage__hint">{SUB_SEAT_NOTE}</p> : null}
          <Button variant="danger" size="sm" onClick={() => onRemove(person)}>移出组织</Button>
        </div>
      ) : null}
    </aside>
  );
}
