/**
 * Decision record (GUI rework P2 layer 5, 2026-12-09; P2-plan §1.7, §2.1, F §8.3, §8.7-1):
 * - One pure view for the Agent object panel, shared by preview and production. It is not a page: its root is F's
 *   `ObjectPanelFrame`, whose bar carries 「关闭面板」. The header holds the avatar, the name, the status line and
 *   `<ObjectOrgPill>` (P3 fills it; without P3 it renders nothing); 「编辑」 sits in the frame's actions.
 * - The tab strip appears only with two tabs. Loading, failure (with 重试) and an unreachable list replace the body; a
 *   deleted agent renders nothing because the controller closes the panel.
 * - A control whose action is missing is not rendered: 启用, 重命名, 删除 Agent, 编辑, the members link, the 网关账号
 *   link and the recap link. Without the 网关账号 action the credential row is plain text. Library rows are not
 *   clickable in stage 2.
 */
import { Avatar } from '../../../../components/avatar';
import {
  Button,
  EmptyState,
  ErrorState,
  ListRow,
  LoadingState,
  Switch,
  Tabs,
} from '../../../../components/primitives';
import { ObjectOrgPill, ObjectPanelFrame } from '../../../../components/shell';
import { DeleteAgentDialog, type DeleteAgentDialogProps } from './DeleteAgentDialog';
import { RenameAgentDialog } from './RenameAgentDialog';
import {
  PANEL_TABS,
  type AgentPanelActions,
  type AgentPanelViewModel,
} from './agent-panel-view-model';
import './agent-panel.css';

export interface AgentPanelViewProps {
  readonly agentId: string;
  readonly model: AgentPanelViewModel;
  readonly actions: AgentPanelActions;
  readonly deleteDialog?: DeleteAgentDialogProps | null;
}

export const RECAP_LINK_TEXT = '这个对话推送到动态的 recap →';

function LinkValue({ label, onSelect }: { readonly label: string; readonly onSelect?: () => void }) {
  return onSelect ? <Button variant="ghost" size="sm" onClick={onSelect}>{label}</Button> : <>{label}</>;
}

function SettingsBody({ model, actions }: { readonly model: AgentPanelViewModel; readonly actions: AgentPanelActions }) {
  const { rows } = model;
  return (
    <div className="agent-panel__section">
      {actions.onToggle ? (
        <div className="agent-panel__switch">
          <Switch
            label="启用"
            checked={model.enabled.checked}
            disabled={model.enabled.busy}
            onChange={actions.onToggle}
          />
        </div>
      ) : null}
      <dl className="agent-panel__facts">
        {rows.members !== null ? (
          <div><dt>成员</dt><dd><LinkValue label={rows.members} onSelect={actions.onOpenMembers} /></dd></div>
        ) : null}
        {rows.cwd !== null ? <div><dt>工作目录</dt><dd className="agent-panel__path">{rows.cwd}</dd></div> : null}
        {rows.responsibility !== null ? <div><dt>职责</dt><dd>{rows.responsibility}</dd></div> : null}
        <div><dt>凭据</dt><dd><LinkValue label={rows.credential} onSelect={actions.onOpenCredential} /></dd></div>
        {rows.platforms !== null ? <div><dt>平台接入</dt><dd>{rows.platforms}</dd></div> : null}
      </dl>
      {actions.onOpenRecap ? (
        <Button variant="ghost" size="sm" onClick={actions.onOpenRecap}>{RECAP_LINK_TEXT}</Button>
      ) : null}
      {actions.onRenameOpen || actions.onDeleteOpen ? (
        <div className="agent-panel__footer">
          {actions.onRenameOpen ? <Button variant="secondary" onClick={actions.onRenameOpen}>重命名</Button> : null}
          {actions.onDeleteOpen ? <Button variant="danger" onClick={actions.onDeleteOpen}>删除 Agent</Button> : null}
        </div>
      ) : null}
    </div>
  );
}

function LibraryBody({ library }: { readonly library: NonNullable<AgentPanelViewModel['library']> }) {
  if (library.status === 'loading') return <LoadingState title="正在读取资料" />;
  if (library.status === 'error') return <ErrorState title="资料读取失败" message={library.message ?? ''} />;
  if (library.status === 'empty') return <EmptyState title="还没有资料" />;
  return (
    <div className="agent-panel__library" role="list" aria-label="资料库">
      {library.items.map((item) => (
        <div role="listitem" key={item.id}>
          <ListRow title={item.title} subtitle={item.source} meta={item.updated} />
        </div>
      ))}
    </div>
  );
}

function Body({ model, actions }: { readonly model: AgentPanelViewModel; readonly actions: AgentPanelActions }) {
  if (model.status === 'loading') return <LoadingState />;
  if (model.status === 'error') return <ErrorState message={model.error ?? ''} retryable onRetry={actions.onRetry} />;
  if (model.status === 'unavailable') return <EmptyState title="这个会话读不到 Agent 列表" />;
  if (model.status === 'gone') return null;
  if (model.tab === 'library' && model.library) return <LibraryBody library={model.library} />;
  return <SettingsBody model={model} actions={actions} />;
}

export function AgentPanelView({ agentId, model, actions, deleteDialog }: AgentPanelViewProps) {
  const ready = model.status === 'ready';
  const header = (
    <div className="agent-panel__head">
      <Avatar subject={model.avatar} activity={model.activity} size={40} decorative />
      <div className="agent-panel__identity">
        <h2 className="agent-panel__name">{model.title}</h2>
        {ready ? <span className="agent-panel__status">{model.statusLine}</span> : null}
      </div>
      <ObjectOrgPill subject={{ kind: 'agent', agentId }} />
    </div>
  );
  const tabs = ready && model.tabs.length > 1 ? (
    <Tabs
      label="Agent 面板"
      value={model.tab}
      items={PANEL_TABS.filter((item) => model.tabs.includes(item.id))}
      onChange={actions.onTab}
    />
  ) : undefined;
  return (
    <ObjectPanelFrame
      title={model.title}
      onClose={actions.onClose}
      header={header}
      actions={actions.onEdit && ready ? <Button variant="secondary" size="sm" onClick={actions.onEdit}>编辑</Button> : undefined}
      tabs={tabs}
    >
      <div className="agent-panel">
        <Body model={model} actions={actions} />
      </div>
      {model.rename ? (
        <RenameAgentDialog
          name={model.title}
          value={model.rename.value}
          busy={model.rename.busy}
          onChange={actions.onRenameChange}
          onSave={actions.onRenameSave}
          onCancel={actions.onRenameCancel}
        />
      ) : null}
      {deleteDialog ? <DeleteAgentDialog {...deleteDialog} /> : null}
    </ObjectPanelFrame>
  );
}
