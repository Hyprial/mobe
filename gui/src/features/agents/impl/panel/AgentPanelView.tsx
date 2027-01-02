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
 * Decision record (issue #1502, 2026-12-20; journey #1469 E4/E5, supersedes 「编辑」 in the frame's actions):
 * - The Agent's own actions sit in a row under its name and status, inside the header: 「编辑资料」 and the organisation
 *   pill. Nothing goes in the frame's bar, which keeps only 「关闭面板」, so no button floats in the corner.
 * - 「编辑资料」 is the one place to change the name and profile: it opens the edit page when the composition offers it,
 *   else the name dialog. There is no separate 「重命名」. The settings footer holds 「重置」 (every Agent) and
 *   「删除 Agent」 (not for the main Agent, whose controller leaves the action out).
 * Decision record (t1rd review of #1532, 2026-12-21):
 * - The harness count row is labelled 「harness」 (journey vocabulary), not 「成员」.
 * - 工作目录 is one line with a middle ellipsis: the head truncates, the last two path segments stay; the full path is
 *   the hover title, and 「复制工作目录」 copies it when the controller offers `onCopyCwd`.
 * - The footer keeps 「删除 Agent」 last; 「重置」 sits before it as a ghost button, never louder than delete.
 * - Under 启用 the view says `enabled.reason` in place, with 「去设置」 to the members settings when that link exists;
 *   a cell-only reason disables the switch.
 */
import type { ReactNode } from 'react';
import { Avatar } from '../../../../components/avatar';
import {
  Button,
  EmptyState,
  ErrorState,
  IconButton,
  ListRow,
  LoadingState,
  Switch,
  Tabs,
} from '../../../../components/primitives';
import { ObjectOrgPill, ObjectPanelFrame } from '../../../../components/shell';
import { DeleteAgentDialog, type DeleteAgentDialogProps } from './DeleteAgentDialog';
import { RenameAgentDialog } from './RenameAgentDialog';
import { ResetAgentDialog, type ResetAgentDialogProps } from './reset/ResetAgentDialog';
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
  readonly orgSections?: ReactNode;
  readonly deleteDialog?: DeleteAgentDialogProps | null;
  readonly resetDialog?: ResetAgentDialogProps | null;
}

export const RECAP_LINK_TEXT = '这个对话推送到动态的 recap →';

function LinkValue({ label, onSelect }: { readonly label: string; readonly onSelect?: () => void }) {
  return onSelect ? <Button variant="ghost" size="sm" onClick={onSelect}>{label}</Button> : <>{label}</>;
}

/** Splits a path so its last two segments stay visible while the head truncates. */
export function splitPath(path: string): { readonly head: string; readonly tail: string } {
  const parts = path.split('/');
  if (parts.length <= 3) return { head: '', tail: path };
  const tail = '/' + parts.slice(-2).join('/');
  return { head: path.slice(0, path.length - tail.length), tail };
}

function PathValue({ path, onCopy }: { readonly path: string; readonly onCopy?: () => void }) {
  const { head, tail } = splitPath(path);
  return (
    <span className="agent-panel__path-row">
      <span className="agent-panel__path" title={path}>
        {head ? <span className="agent-panel__path-head">{head}</span> : null}
        <span className="agent-panel__path-tail">{tail}</span>
      </span>
      {onCopy ? <IconButton icon="copy" label="复制工作目录" onClick={onCopy} /> : null}
    </span>
  );
}

function SettingsBody({ model, actions, orgSections }: Pick<AgentPanelViewProps, 'model' | 'actions' | 'orgSections'>) {
  const { rows } = model;
  return (
    <div className="agent-panel__section">
      {actions.onToggle ? (
        <div className="agent-panel__switch">
          <Switch
            label="启用"
            checked={model.enabled.checked}
            disabled={model.enabled.busy || model.enabled.blocked}
            onChange={actions.onToggle}
          />
          {model.enabled.reason ? (
            <p className="agent-panel__reason" role="status">
              <span>{model.enabled.reason}</span>
              {actions.onOpenMembers ? (
                <Button variant="ghost" size="sm" onClick={actions.onOpenMembers}>去设置</Button>
              ) : null}
            </p>
          ) : null}
        </div>
      ) : null}
      <dl className="agent-panel__facts">
        {rows.members !== null ? (
          <div><dt>harness</dt><dd><LinkValue label={rows.members} onSelect={actions.onOpenMembers} /></dd></div>
        ) : null}
        {rows.cwd !== null ? (
          <div><dt>工作目录</dt><dd className="agent-panel__path-cell"><PathValue path={rows.cwd} onCopy={actions.onCopyCwd} /></dd></div>
        ) : null}
        {rows.responsibility !== null ? <div><dt>职责</dt><dd>{rows.responsibility}</dd></div> : null}
        <div><dt>凭据</dt><dd><LinkValue label={rows.credential} onSelect={actions.onOpenCredential} /></dd></div>
        {rows.platforms !== null ? <div><dt>平台接入</dt><dd>{rows.platforms}</dd></div> : null}
      </dl>
      {orgSections}
      {actions.onOpenRecap ? (
        <Button variant="ghost" size="sm" onClick={actions.onOpenRecap}>{RECAP_LINK_TEXT}</Button>
      ) : null}
      {actions.onResetOpen || actions.onDeleteOpen ? (
        <div className="agent-panel__footer">
          {actions.onResetOpen ? <Button variant="ghost" onClick={actions.onResetOpen}>重置</Button> : null}
          {actions.onDeleteOpen ? <Button variant="danger" onClick={actions.onDeleteOpen}>删除 Agent</Button> : null}
        </div>
      ) : null}
    </div>
  );
}

function LibraryBody({ library, onOpenMembers }: {
  readonly library: NonNullable<AgentPanelViewModel['library']>;
  readonly onOpenMembers?: AgentPanelActions['onOpenLibraryMembers'];
}) {
  if (library.status === 'loading') return <LoadingState title="正在读取资料" />;
  if (library.status === 'error') return <ErrorState title="资料读取失败" message={library.message ?? ''} />;
  if (library.status === 'empty') {
    const action = onOpenMembers ? { label: '运行设置', onClick: onOpenMembers } : undefined;
    return <EmptyState title="暂无资料" description="请在运行设置中选择资料库。" action={action} />;
  }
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

function Body({ model, actions, orgSections }: Pick<AgentPanelViewProps, 'model' | 'actions' | 'orgSections'>) {
  if (model.status === 'loading') return <LoadingState />;
  if (model.status === 'error') return <ErrorState message={model.error ?? ''} retryable onRetry={actions.onRetry} />;
  if (model.status === 'unavailable') return <EmptyState title="这个会话读不到 Agent 列表" />;
  if (model.status === 'gone') return null;
  if (model.tab === 'library' && model.library) {
    return <LibraryBody library={model.library} onOpenMembers={actions.onOpenLibraryMembers} />;
  }
  return <SettingsBody model={model} actions={actions} orgSections={orgSections} />;
}

export function AgentPanelView({ agentId, model, actions, orgSections, deleteDialog, resetDialog }: AgentPanelViewProps) {
  const ready = model.status === 'ready';
  const editProfile = ready ? actions.onEdit ?? actions.onRenameOpen : undefined;
  const header = (
    <div className="agent-panel__head">
      <Avatar subject={model.avatar} activity={model.activity} size={48} decorative />
      <div className="agent-panel__identity">
        <h2 className="agent-panel__name">{model.title}</h2>
        {ready ? <span className="agent-panel__status">{model.statusLine}</span> : null}
        <div className="agent-panel__actions">
          {editProfile ? <Button variant="secondary" size="sm" onClick={editProfile}>编辑资料</Button> : null}
          <ObjectOrgPill subject={{ kind: 'agent', agentId }} />
        </div>
      </div>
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
      tabs={tabs}
    >
      <div className="agent-panel">
        <Body model={model} actions={actions} orgSections={orgSections} />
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
      {resetDialog ? <ResetAgentDialog {...resetDialog} /> : null}
    </ObjectPanelFrame>
  );
}
