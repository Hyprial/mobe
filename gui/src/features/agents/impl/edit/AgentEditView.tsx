/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.1–§1.6, §2.1, F §9.1–§9.8):
 * - One pure view for 「创建 Agent」 and 「编辑 <名>」, shared by preview and production. Its root is `ShellPage`
 *   without `onBack`: the shell draws the one back control and it returns to chat, the draft staying in the store.
 *   The view sets no `data-page` and never reads `data-shell-page`.
 * - Loading, failure (with 重试), a deleted agent and an unreachable page each replace the tabs; a deleted agent has
 *   no extra button because the shell's back control already leads to chat.
 * - While reviewing, the review sheet replaces the tabs. Editors open as dialogs over the current tab.
 * - Footer: 「创建」 while creating (disabled until a name is typed); 「检查并发布」, 「放弃改动」 (only when dirty) and
 *   「删除 Agent」 while editing. A control whose action is missing is not rendered. No button is named 新建, 返回,
 *   返回对话, 设备, 动态 or 我的账号, which the shell already uses.
 */
import { ShellPage } from '../../../../components/shell';
import type { CreationResult } from '../launch/creation';
import { Button, EmptyState, ErrorState, LoadingState, Notice, Tabs } from '../../../../components/primitives';
import { EDIT_TABS, type AgentEditActions, type AgentEditViewModel } from './agent-edit-view-model';
import { ReviewSheet } from './review/ReviewSheet';
import { AdapterMemberEditor } from './sections/AdapterMemberEditor';
import { BasicsSection } from './sections/BasicsSection';
import { ConnectionEditor } from './sections/ConnectionEditor';
import { FlowSection } from './sections/FlowSection';
import { HarnessMemberEditor } from './sections/HarnessMemberEditor';
import { MembersSection } from './sections/MembersSection';
import './agent-edit.css';

export interface AgentEditViewProps {
  readonly unconfirmed?: string;
  readonly entry?: {
    readonly result?: CreationResult;
    readonly problem?: string;
    readonly opening: boolean;
    readonly onChat?: () => void;
    readonly onManage?: () => void;
    readonly onContacts?: () => void;
    readonly dismiss: () => void;
  };
  readonly model: AgentEditViewModel;
  readonly actions: AgentEditActions;
  readonly focusTitle?: boolean;
  readonly onSetup?: () => void;
}

function TabBody({ model, actions }: AgentEditViewProps) {
  switch (model.tab) {
    case 'members':
    case 'run':
      return <MembersSection creating={model.mode === 'create'} members={model.members} run={model.run} readOnlyStructure={model.readOnlyStructure} actions={actions} />;
    case 'flow':
      return <FlowSection flow={model.flow} members={model.members} actions={model.readOnlyStructure ? {} : actions} />;
    default:
      return <BasicsSection basics={model.basics} actions={actions} />;
  }
}

function Editor({ model, actions }: AgentEditViewProps) {
  const editor = model.editor;
  if (editor === null) return null;
  if (editor.kind === 'harness') {
    return <HarnessMemberEditor editor={editor} readOnlyStructure={model.readOnlyStructure} actions={actions} />;
  }
  if (model.readOnlyStructure) return null;
  if (editor.kind === 'adapter') return <AdapterMemberEditor editor={editor} actions={actions} />;
  return <ConnectionEditor editor={editor} actions={actions} />;
}

function Footer({ model, actions }: AgentEditViewProps) {
  if (model.mode === 'create') {
    return (
      <div className="agent-edit__footer">
        {actions.onCreate ? (
          <Button
            variant="primary"
            loading={model.creating}
            disabled={model.basics.displayName.trim() === ''}
            onClick={actions.onCreate}
          >
            创建
          </Button>
        ) : null}
      </div>
    );
  }
  return (
    <>
      {model.revision !== null ? (
        <p className="agent-edit__note">{`各页的改动一起检查、一起发布（cell 当前版本 r${model.revision}）。`}</p>
      ) : null}
      <div className="agent-edit__footer">
        {actions.onReview ? <Button variant="primary" onClick={actions.onReview}>检查并发布</Button> : null}
        {actions.onTryChat && <Button loading={actions.openingTrial} onClick={actions.onTryChat}>试聊</Button>}
        {actions.onDiscard && model.dirty ? <Button variant="secondary" onClick={actions.onDiscard}>放弃改动</Button> : null}
        {actions.onDelete ? <Button variant="danger" onClick={actions.onDelete}>删除 Agent</Button> : null}
      </div>
    </>
  );
}

function Body({ model, actions, unconfirmed }: AgentEditViewProps) {
  if (unconfirmed) {
    return <Notice title={unconfirmed} tone="warning"
      action={actions.onOpenContacts ? { label: '去通讯录查看', onClick: actions.onOpenContacts } : undefined}>
      无法确认可编辑的 Agent，请先核对通讯录。未继续配置或启动。
    </Notice>;
  }
  if (model.firstStart) {
    const { state, message } = model.firstStart;
    return (
      <div className="agent-edit__review">
        <Notice tone={state === 'starting' ? 'info' : 'warning'} role="status" title="模型设置已保存">{message}</Notice>
        <div className="agent-edit__footer">
          {actions.onResumeStart && <Button variant="primary" onClick={actions.onResumeStart}>
            {state === 'failed' ? '重试启动' : '核对运行状态'}
          </Button>}
          {actions.onDismissStart && <Button variant="secondary" onClick={actions.onDismissStart}>返回设置</Button>}
        </div>
      </div>
    );
  }
  if (model.status === 'loading') return <LoadingState />;
  if (model.status === 'error') {
    return <ErrorState message={model.error ?? '读取 Agent 失败。'} retryable onRetry={actions.onRetry} />;
  }
  if (model.status === 'gone') return <EmptyState title="这个 Agent 已不存在" />;
  if (model.status === 'unavailable') return <EmptyState title="暂时无法编辑这个 Agent" description={model.error ?? undefined} />;
  if (model.mode === 'create' && model.publish.state === 'unknown') {
    return (
      <>
        <Notice tone="warning" role="alert" title="创建结果未知">
          {model.error}
          请求可能已生效。请先去通讯录核对 Agent 列表。重试会再次发送创建请求，可能创建重复的 Agent。
        </Notice>
        <div className="agent-edit__footer">
          {actions.onOpenContacts ? <Button variant="primary" disabled={model.creating} onClick={actions.onOpenContacts}>去通讯录查看</Button> : null}
          {actions.onRetryCreate ? <Button variant="secondary" loading={model.creating} onClick={actions.onRetryCreate}>重试创建</Button> : null}
          {actions.onDiscard ? <Button variant="secondary" disabled={model.creating} onClick={actions.onDiscard}>放弃草稿</Button> : null}
        </div>
      </>
    );
  }
  if (model.review !== null) return <ReviewSheet review={model.review} publish={model.publish} modelSaveBlocked={model.modelSaveBlocked} observedCwd={model.run.observedCwd} observedCellRevision={model.run.observedCellRevision} actions={actions} />;
  const visibleTab = model.tab === 'run' ? 'members' : model.tab;
  return (
    <>
      {model.mode === 'create' && model.error && (
        <Notice tone="danger" title="创建失败"><span>{model.error}</span> 请修改后重试。</Notice>
      )}
      <Tabs label="Agent 设置" value={visibleTab} items={EDIT_TABS} onChange={actions.onTab} className="agent-edit__tabs" />
      <div className="agent-edit__panel" role="tabpanel" aria-label={EDIT_TABS.find((tab) => tab.id === visibleTab)?.label}>
        <TabBody model={model} actions={actions} />
      </div>
      <Footer model={model} actions={actions} />
      <Editor model={model} actions={actions} />
    </>
  );
}

function CreationNotice({ entry, model }: Required<Pick<AgentEditViewProps, 'entry' | 'model'>>) {
  const { result, problem, onChat, onManage, onContacts, opening, dismiss } = entry;
  if (!result) {
    return <Notice tone="warning" action={onContacts ? { label: '去通讯录查看', onClick: onContacts } : undefined}>
      {problem ?? '请在通讯录核对 Agent 列表。'}
    </Notice>;
  }
  return (
    <Notice tone={result.problems.length ? 'warning' : 'positive'} title={result.title}
      onDismiss={dismiss} dismissLabel="关闭创建结果">
      <div>{result.launch}{model.run.runState && !result.launch.includes(model.run.runState) ? model.run.runState : null}</div>
      {result.problems.length > 0 && <div>{result.problems.join('')}</div>}
      {!onChat && <div>当前连接或权限无法开始对话。</div>}
      {problem && <div>{problem}</div>}
      <div className="agent-edit__result-actions">
        {onChat && <Button variant="primary" loading={opening} onClick={onChat}>开始对话</Button>}
        {onManage ? <Button variant="secondary" onClick={onManage}>管理 Agent</Button>
          : onContacts && <Button variant="secondary" onClick={onContacts}>去通讯录查看</Button>}
      </div>
    </Notice>
  );
}

export function AgentEditView({ model, actions, onSetup, focusTitle = false, entry, unconfirmed }: AgentEditViewProps) {
  return (
    <ShellPage title={model.title} className="agent-edit" focusTitle={focusTitle}>
      {entry && model.status !== 'loading' && <CreationNotice model={model} entry={entry} />}
      {onSetup && model.status === 'ready' && model.publish.state !== 'unknown' &&
        <div className="device-tools__actions">
          <Button onClick={onSetup} disabled={model.creating}>添加本机模型账号</Button>
          <span>也可以先创建，稍后配置。</span>
        </div>}
      <Body model={model} actions={actions} unconfirmed={unconfirmed} />
    </ShellPage>
  );
}
