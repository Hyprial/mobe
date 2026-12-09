/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.1–§1.6, §2.1, F §9.1–§9.8):
 * - One view for 「创建 Agent」 and 「编辑 <名>」, shared by preview and production. `ShellPage` supplies the back
 *   control and returns to chat, the draft staying in the store. The edit heading receives focus when the page is ready.
 *   The view sets no `data-page` and never reads `data-shell-page`.
 * - Loading, failure (with 重试), a deleted agent and an unreachable page each replace the tabs; a deleted agent has
 *   no extra button because the shell's back control already leads to chat.
 * - While reviewing, the review sheet replaces the tabs. Editors open as dialogs over the current tab.
 * - Footer: 「创建」 while creating (disabled until a name is typed); 「检查并发布」, 「放弃改动」 (only when dirty) and
 *   「删除 Agent」 while editing. A control whose action is missing is not rendered. No button is named 新建, 返回,
 *   返回对话, 设备, 动态 or 我的账号, which the shell already uses.
 */
import { useId, useLayoutEffect, useRef } from 'react';
import { ShellPage } from '../../../../components/shell';
import { Button, EmptyState, ErrorState, LoadingState, Tabs } from '../../../../components/primitives';
import { EDIT_TABS, type AgentEditActions, type AgentEditViewModel } from './agent-edit-view-model';
import { ReviewSheet } from './review/ReviewSheet';
import { AdapterMemberEditor } from './sections/AdapterMemberEditor';
import { BasicsSection } from './sections/BasicsSection';
import { ConnectionEditor } from './sections/ConnectionEditor';
import { FlowSection } from './sections/FlowSection';
import { HarnessMemberEditor } from './sections/HarnessMemberEditor';
import { MembersSection } from './sections/MembersSection';
import { RunSection } from './sections/RunSection';
import './agent-edit.css';

export interface AgentEditViewProps {
  readonly model: AgentEditViewModel;
  readonly actions: AgentEditActions;
}

function TabBody({ model, actions }: AgentEditViewProps) {
  switch (model.tab) {
    case 'members':
      return <MembersSection members={model.members} readOnlyStructure={model.readOnlyStructure} actions={actions} />;
    case 'flow':
      return <FlowSection flow={model.flow} actions={model.readOnlyStructure ? {} : actions} />;
    case 'run':
      return <RunSection run={model.run} actions={actions} />;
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
        {actions.onDiscard && model.dirty ? <Button variant="secondary" onClick={actions.onDiscard}>放弃改动</Button> : null}
        {actions.onDelete ? <Button variant="danger" onClick={actions.onDelete}>删除 Agent</Button> : null}
      </div>
    </>
  );
}

function Body({ model, actions }: AgentEditViewProps) {
  if (model.status === 'loading') return <LoadingState />;
  if (model.status === 'error') {
    return <ErrorState message={model.error ?? '读取 Agent 失败。'} retryable onRetry={actions.onRetry} />;
  }
  if (model.status === 'gone') return <EmptyState title="这个 Agent 已不存在" />;
  if (model.status === 'unavailable') return <EmptyState title="暂时无法编辑这个 Agent" description={model.error ?? undefined} />;
  if (model.review !== null) return <ReviewSheet review={model.review} publish={model.publish} modelSaveBlocked={model.modelSaveBlocked} actions={actions} />;
  return (
    <>
      <Tabs label="Agent 设置" value={model.tab} items={EDIT_TABS} onChange={actions.onTab} className="agent-edit__tabs" />
      <div className="agent-edit__panel" role="tabpanel" aria-label={EDIT_TABS.find((tab) => tab.id === model.tab)?.label}>
        <TabBody model={model} actions={actions} />
      </div>
      <Footer model={model} actions={actions} />
      <Editor model={model} actions={actions} />
    </>
  );
}

export function AgentEditView({ model, actions }: AgentEditViewProps) {
  const headingId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const editReady = model.mode === 'edit' && model.status === 'ready';
  useLayoutEffect(() => {
    if (editReady) heading.current?.focus();
  }, [editReady]);

  return (
    <section className="agent-edit" aria-labelledby={headingId}>
      <ShellPage title={<h1 id={headingId} ref={heading} tabIndex={-1} className="agent-edit__heading">{model.title}</h1>}>
        <Body model={model} actions={actions} />
      </ShellPage>
    </section>
  );
}
