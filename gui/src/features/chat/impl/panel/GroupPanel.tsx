/**
 * Decision record (GUI rework P1 layer F, 2026-12-09; P1-plan §1.13–§1.15):
 * - One frame, four views. No 资料库 tab is drawn while only 成员 exists, and 「所在空间」 is not drawn because a
 *   group does not belong to an organisation (owner decision #2).
 * - 「管理成员」 (#2433) holds 「＋ 添加成员」 and one 「移除」 per member. Both ask for confirmation in a dialog that names
 *   the group and the account. An unsettled removal is drawn on its row, or above the content when the row is not shown.
 * - Title refusals render under the input with the typed text kept; an unknown result replaces 保存 with
 *   重新确认 and locks the input so the retried key carries the same title.
 * - DEV-UI-04 (2026-12-12): adds search, surviving selected chips/count and explicit cancel in AddMembers,
 *   cross-owner refusal alert markup, and role-specific application and approval actions.
 * - An unsettled add is drawn once: on its candidate row while that row is listed, otherwise above the
 *   candidate list, so it stays reachable while candidates load, fail to load or no longer include the member.
 */
import './panels.css';
import { LeaveInPanel } from '../departure/Departure';
import { ReviewApplications } from '../admission/Admission';
import { useId } from 'react';
import { MemberSelection } from '../members/MemberSelection';
import { Avatar } from '../../../../components/avatar';
import { Button, EmptyState, ErrorState, ConfirmDialog, Field, ListRow, LoadingState, Notice, Switch } from '../../../../components/primitives';
import { ObjectOrgPill, ObjectPanelFrame } from '../../../../components/shell';
import { GROUP_TITLE_MAX_LENGTH } from '../new/new-view-model';
import type { GroupPanelActions, GroupPanelModel } from './group-panel-model';

interface Props { readonly search?: import('react').ReactNode; readonly model: GroupPanelModel; readonly actions: GroupPanelActions }

function AddMembers({ model, actions }: Props) {
  const { add } = model;
  const locked = add.busy || add.failed !== null;
  const inlineFailure = add.status === 'ready' && add.visibleCandidates.some(row => row.id === add.failed?.id);
  const failure = add.failed && (inlineFailure || add.failed.targetNotice) ? (
    <div
      className="chat-panel__controls"
      role={add.failed.crossOwner ? 'alert' : 'status'}
      data-rejection-kind={add.failed.crossOwner ? 'cross-owner' : undefined}
    >
      {!inlineFailure && <span>{add.failed.targetNotice}</span>}
      <span>{add.failed.notice}</span>
      {actions.onVerify && <Button variant="ghost" size="sm" onClick={actions.onVerify}>核实结果</Button>}
      {actions.onDismissMember && <Button variant="ghost" size="sm" onClick={actions.onDismissMember}>放弃</Button>}
    </div>
  ) : null;
  const recovery = inlineFailure ? null : failure;
  if (add.status === 'loading') return <>{recovery}<LoadingState title="正在读取成员" /></>;
  if (add.status === 'error') return <>{recovery}<ErrorState title="成员读取失败" message={add.error ?? '暂时读不到可加入的成员。'}
    retryable={Boolean(actions.onRetryCandidates)} onRetry={actions.onRetryCandidates} /></>;
  const scope = add.scopeHint ? (
    <Notice action={actions.onRefreshRoster
      ? { label: '重新读取组织成员', onClick: actions.onRefreshRoster, disabled: locked }
      : undefined}>{add.scopeHint}</Notice>
  ) : null;
  if (add.candidates.length === 0) return <>{recovery}{scope}<EmptyState title={scope || recovery ? '当前没有可选成员' : '所有成员都已在群里'} /></>;
  return <>
    {recovery}
    {scope}
    <MemberSelection query={add.searchQuery} locked={locked}
      selected={add.selectedItems} onSearch={actions.onSearchCandidates} onToggle={actions.onToggle} />
    {add.visibleCandidates.length === 0 ? (
      <EmptyState
        title="没有匹配的成员"
        action={actions.onSearchCandidates ? { label: '清空搜索', onClick: () => actions.onSearchCandidates?.('') } : undefined}
      />
    ) : (
      <ul className="chat-panel__members" aria-label="待添加成员">
        {add.visibleCandidates.map(row => <li key={row.id}>
          <ListRow title={row.label} subtitle={row.choiceLabel ? `成员 · ${row.accountLabel}` : row.typeLabel}
            className={row.choiceLabel && 'chat-panel__same-name'} leading={<Avatar size={32} subject={row.avatar} decorative />}
            trailing={<input type="checkbox" className="chat-panel__check" aria-label={row.choiceLabel ?? row.label} checked={add.selected.includes(row.id)}
              disabled={locked || Boolean(row.blocked)} onChange={event => actions.onToggle(row.id, event.target.checked)} />} />
          {row.blocked && row.blocked !== add.scopeHint && <span>{row.blocked}</span>}
          {add.failed?.id === row.id && failure}
        </li>)}
      </ul>
    )}
    <div className="chat-panel__actions">
      <Button variant="primary" disabled={add.selected.length === 0 || model.operationOpen || add.failed !== null} loading={add.busy}
        onClick={actions.onReviewSelected}>下一步</Button>
      {actions.onCancelAdd && (
        <Button variant="secondary" disabled={add.busy || Boolean(actions.onVerify)}
          onClick={actions.onCancelAdd}>取消</Button>
      )}
    </div>
  </>;
}

function Removal({ model, actions }: Props) {
  const { removal } = model;
  if (!removal) return null;
  const absent = removal.status === 'unknown' && model.status === 'ready' && !model.members.some(row => row.id === removal.id);
  return <div className="chat-panel__controls" role={removal.status === 'rejected' ? 'alert' : 'status'}>
    <span>{absent ? `${removal.name} 已不在群里。` : `移除 ${removal.name}`}</span>
    <span>{removal.notice}</span>
    {removal.status === 'unknown' && actions.onVerify && <Button variant="ghost" size="sm" onClick={actions.onVerify}>核实结果</Button>}
    {actions.onDismissRemove && <Button variant="ghost" size="sm" onClick={actions.onDismissRemove}>
      {removal.status === 'unknown' ? '放弃' : '知道了'}
    </Button>}
  </div>;
}

function ManageMembers({ model, actions }: Props) {
  return <>
    <h3>管理成员</h3>
    {model.unconfirmedAdd && <p className="chat-panel__controls" role="status">
      添加 {model.unconfirmedAdd} 的结果未知。请先进入「添加成员」处理。
    </p>}
    <ul className="chat-panel__members" aria-label="群聊成员">
      {model.members.map(row => <li key={row.id} className="chat-panel__member-item">
        <div className="chat-panel__member-row">
          <ListRow title={row.label} subtitle={[row.accountLabel, row.typeLabel].filter(Boolean).join(' · ')}
            className={row.choiceLabel && 'chat-panel__same-name'} leading={<Avatar subject={row.avatar} size={32} decorative />} />
          {row.removable && <Button variant="ghost" size="sm" aria-label={`移除 ${row.choiceLabel ?? row.label}`} disabled={!actions.onRemove}
            onClick={() => actions.onRemove?.(row.id)}>移除</Button>}
        </div>
        {model.removal?.id === row.id && <Removal model={model} actions={actions} />}
      </li>)}
    </ul>
    {actions.onAdd && <div className="chat-panel__role-actions">
      <Button variant="secondary" disabled={model.operationOpen && !model.unconfirmedAdd} onClick={actions.onAdd}>＋ 添加成员</Button>
    </div>}
  </>;
}

function Confirmation({ model, actions }: Props) {
  const { confirm } = model;
  if (!confirm) return null;
  const adding = confirm.kind === 'add';
  const targets = adding ? confirm.targets : [confirm.target];
  const consequence = adding ? '确认后将直接成为群成员。'
    : confirm.target.accountLabel ? '移除后无法在本群发言，仍保留组织成员身份。' : '移除后无法在本群发言。';
  return <ConfirmDialog open tone={adding ? 'default' : 'danger'}
    title={adding ? `添加到「${model.title}」？` : `移出「${model.title}」？`}
    confirmLabel={adding ? '确认添加' : '确认移除'} onConfirm={actions.onConfirm} onCancel={actions.onCancelConfirm}
    body={<>
      <ul className="chat-panel__members" aria-label={adding ? '将添加的成员' : '将移除的成员'}>
        {targets.map(row => <li key={row.id}>
          <ListRow title={row.label} subtitle={row.accountLabel ?? row.typeLabel}
            className={row.choiceLabel && 'chat-panel__same-name'} leading={<Avatar subject={row.avatar} size={32} decorative />} />
        </li>)}
      </ul>
      <p>{consequence}</p>
    </>} />;
}

function GroupName({ model, actions }: Props) {
  const titleId = useId();
  const { titleWrite } = model;
  if (model.view !== 'edit') return <ListRow title="群聊名称" subtitle={model.title} />;
  return <form className="chat-panel__form" onSubmit={event => { event.preventDefault(); actions.onSaveTitle?.(); }}>
    {actions.onAvatar && <Button variant="secondary" onClick={actions.onAvatar}>更换头像</Button>}
    <Field label="群聊名称" htmlFor={titleId} error={titleWrite.error ?? undefined}>
      <input id={titleId} className="ui-input" value={model.titleDraft} maxLength={GROUP_TITLE_MAX_LENGTH}
        disabled={titleWrite.busy || titleWrite.unknown} onChange={event => actions.onTitleDraft(event.target.value)} />
    </Field>
    {titleWrite.unknown ? <div className="chat-panel__controls" role="status">
      <span>结果未知</span>
      <Button onClick={actions.onConfirmTitle}>重新确认</Button>
    </div> : <Button type="submit" loading={titleWrite.busy} disabled={titleWrite.busy || !actions.onSaveTitle}>保存</Button>}
  </form>;
}

export function GroupPanel({ model, actions, search }: Props) {
  return (
    <ObjectPanelFrame title={model.title} onClose={actions.onClose}
      actions={model.view === 'members'
        ? actions.onEdit && <Button variant="ghost" size="sm" onClick={actions.onEdit}>编辑</Button>
        : <Button variant="ghost" size="sm" onClick={actions.onBack}>返回</Button>}
      header={<div className="chat-panel__identity">
        <Avatar subject={model.avatar} size={48} decorative />
        <div>
          <h2>{model.title}</h2>
          {model.status === 'ready' && <span>{model.members.length} 位成员</span>}
          <ObjectOrgPill subject={{ kind: 'group', conversationId: model.id }} />
        </div>
      </div>}>
      <div className="chat-panel__content">
        {model.unconfirmedAdd && model.view !== 'manage' && model.view !== 'add' && (
          <p className="chat-panel__controls" role="status">添加成员的结果未知。</p>
        )}
        {model.removal && !(model.status === 'ready' && model.view === 'manage' && model.members.some(row => row.id === model.removal?.id))
          && <Removal model={model} actions={actions} />}
        {model.status === 'loading' ? <LoadingState title="正在读取成员" />
          : model.status === 'error' ? <ErrorState title="成员读取失败" message={model.error ?? '暂时读不到群成员。'}
            retryable={Boolean(actions.onRetryRead)} onRetry={actions.onRetryRead} />
          : model.view === 'add' ? <AddMembers model={model} actions={actions} />
          : model.view === 'manage' ? <ManageMembers model={model} actions={actions} /> : <>
            <GroupName model={model} actions={actions} />
            {model.view === 'members' && search}
            <h3>成员</h3>
            <ul className="chat-panel__members" aria-label="群聊成员">
              {model.members.map(row => <li key={row.id} className="chat-panel__member-item">
                <div className="chat-panel__member-row">
                  <ListRow title={row.label} subtitle={row.typeLabel} leading={<Avatar subject={row.avatar} size={32} decorative />}
                    onClick={model.view === 'members' && row.subject ? () => { if (row.subject) actions.onOpenMember(row.subject); } : undefined} />
                  {actions.onTogglePublish && (
                    <Switch
                      label={`允许 ${row.label} 发布动态`}
                      hideLabel
                      checked={row.canPublish === true}
                      disabled={row.publishBusy === true}
                      onChange={checked => actions.onTogglePublish?.(row.id, checked)}
                    />
                  )}
                </div>
                {row.publishError && <p className="chat-panel__controls" role="alert">{row.publishError}</p>}
              </li>)}
            </ul>
            {model.membershipRole === 'manager' && (actions.review
              ? <ReviewApplications key={model.id} root={model.id} review={actions.review} />
              : <p className="chat-panel__controls" role="status">
                当前会话无法审批入群申请。请由群创建者以管理员身份在支持审批的客户端打开本群成员面板，选择「审批入群申请」。
              </p>)}
            {(actions.onManage || actions.onApplyAgent) && (
              <div className="chat-panel__role-actions">
                {actions.onManage && <Button variant="secondary" onClick={actions.onManage}>管理成员</Button>}
                {actions.onApplyAgent && (
                  <Button variant="secondary" onClick={actions.onApplyAgent}>申请带入 Agent</Button>
                )}
              </div>
            )}
            {actions.leave && <LeaveInPanel key={actions.leave.key} action={actions.leave} title={model.title} />}
          </>}
      </div>
      <Confirmation model={model} actions={actions} />
    </ObjectPanelFrame>
  );
}
