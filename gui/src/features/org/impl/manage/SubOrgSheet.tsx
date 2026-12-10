/*
 * Decision record (GUI rework P3 layer C, 2026-12-09; P3-plan §1.4 子组织):
 * - The sub-organisation sheet shows the name, the lead (read-only, owner #17) and its Agents; Agents the directory
 *   did not give read 状态未确认. 删除子组织 appears only when the controller offers it.
 * - On a narrow screen the sheet covers the page; its close control returns to the sub-organisation list.
 */
import { Avatar } from '../../../../components/avatar';
import { Button, IconButton } from '../../../../components/primitives';
import { ORG_COPY } from '../domain/copy';
import type { SubOrgSheetModel } from './org-manage-view-model';

export function SubOrgSheet({ sheet, onClose, onDelete }: {
  readonly sheet: SubOrgSheetModel;
  readonly onClose: () => void;
  readonly onDelete?: (orgId: string, orgName: string) => void;
}) {
  return (
    <aside className="org-manage__sheet" aria-label={`子组织 ${sheet.name}`}>
      <header className="org-manage__sheet-head">
        <Avatar subject={{ kind: 'org', name: sheet.name }} size={40} decorative />
        <h2 className="org-manage__sheet-title">{sheet.name}</h2>
        <IconButton icon="x" label="返回子组织" onClick={onClose} />
      </header>
      <dl className="org-manage__facts">
        <div>
          <dt>名称</dt>
          <dd>{sheet.name}</dd>
        </div>
        <div>
          <dt>负责人</dt>
          <dd>{sheet.lead}</dd>
        </div>
        <div>
          <dt>Agent</dt>
          <dd>{sheet.agents === null ? ORG_COPY.unknown : sheet.agents.length === 0 ? '还没有 Agent' : sheet.agents.join('、')}</dd>
        </div>
      </dl>
      {onDelete ? (
        <div className="org-manage__sheet-actions">
          <Button variant="danger" size="sm" onClick={() => onDelete(sheet.id, sheet.name)}>删除子组织</Button>
        </div>
      ) : null}
    </aside>
  );
}
