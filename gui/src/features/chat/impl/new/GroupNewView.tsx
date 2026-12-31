/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.12, §2.2, §2.3, layer E):
 * - Pure new-group page framed by `ShellPage title="新建群聊"` with root `data-page="group-new"`.
 * - Name row carries placeholder 「例如：网络架构讨论」 and caps input at 200 characters (§1.15).
 * - Member section renders each candidate as `名 · Agent` or `名` paired with the shared `Switch` primitive.
 * - Without candidates, shows 「还没有可加入的成员」 and disables 「创建群聊」.
 * - DEV-UI-04 (2026-12-12): adds member search, search-independent selected summary with count and chips,
 *   factual owner/device attribution per candidate, organization setup navigation preserving scoped drafts,
 *   explicit cancel, and in-place rejection detail (including cross-owner refusal).
 */
import { useId, type FormEvent } from 'react';
import { MemberSelection } from '../members/MemberSelection';
import { Avatar } from '../../../../components/avatar';
import { Button, ConfirmDialog, EmptyState, ErrorState, LoadingState, Notice, Switch } from '../../../../components/primitives';
import { ShellPage } from '../../../../components/shell';
import {
  GROUP_TITLE_MAX_LENGTH,
  type GroupNewActions,
  type GroupNewViewModel,
} from './new-view-model';
import './new.css';

export interface GroupNewViewProps {
  readonly model: GroupNewViewModel;
  readonly actions: GroupNewActions;
}

export function GroupNewView({ model, actions }: GroupNewViewProps) {
  const nameId = useId();
  const locked = model.busy || model.unknown !== null || Boolean(model.partial);

  function handleSubmit(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    if (!model.canCreate) return;
    actions.onCreate?.();
  }

  return (
    <div className="chat-entry-page" data-page="group-new" data-group-new-status={model.status}>
      <ShellPage title="新建群聊" onBack={actions.onBack}>
        <div className="chat-entry-page__content">
          {model.status === 'unavailable' ? (
            <EmptyState title="当前连接不能新建群聊" />
          ) : model.status === 'loading' ? (
            <LoadingState title="正在读取成员" />
          ) : model.status === 'error' ? (
            <ErrorState
              title="成员读取失败"
              message={model.error ?? '暂时读不到可加入的成员。'}
              retryable={actions.onRetryCandidates !== undefined}
              onRetry={actions.onRetryCandidates}
            />
          ) : (
            <form className="group-new__form" onSubmit={handleSubmit} noValidate>
              {model.partial ? (
                <Notice tone="warning" role="alert" action={actions.onOpenCreated
                  ? { label: '打开原群', onClick: actions.onOpenCreated } : undefined}>
                  {model.partial}
                </Notice>
              ) : model.unknown ? (
                <Notice
                  tone="warning"
                  onDismiss={actions.onDismissCreate}
                  dismissLabel="放弃"
                >
                  <p>建群结果未知。群列表中的同名群无法证明本次创建成功。</p>
                  {model.verification && <p role="status">{model.verification}</p>}
                  <div className="group-new__actions">
                    {actions.onVerifyCreate && <Button size="sm" disabled={model.busy} onClick={actions.onVerifyCreate}>核实结果</Button>}
                    {actions.onRetryCreate && <Button size="sm" variant="secondary" disabled={model.busy} onClick={actions.onRetryCreate}>重试建群</Button>}
                  </div>
                </Notice>
              ) : model.rejected ? (
                <div data-inline-feedback="blocking" data-rejection-kind={model.rejected.crossOwner ? 'cross-owner' : undefined}>
                  <Notice
                    tone="danger"
                    title={model.rejected.crossOwner ? '跨所有者成员受限' : '创建群聊失败'}
                    onDismiss={actions.onDismissCreate}
                    dismissLabel="关闭提示"
                  >
                    {model.rejected.message}
                  </Notice>
                </div>
              ) : null}
              <div className="group-new__name-card">
                <label className="group-new__name-label" htmlFor={nameId}>群聊名称</label>
                <input
                  id={nameId}
                  className="group-new__name-input"
                  type="text"
                  value={model.name}
                  maxLength={GROUP_TITLE_MAX_LENGTH}
                  disabled={locked}
                  placeholder="例如：网络架构讨论"
                  onChange={(event) => actions.onName(event.target.value)}
                />
              </div>
              {actions.onOpenOrgSetup ? (
                <div className="group-new__org-setup">
                  <span className="group-new__org-hint">需要新建组织或邀请成员时，可先前往组织设置，返回后保留当前群名与已选成员。</span>
                  <Button
                    variant="secondary"
                    size="sm"
                    disabled={locked}
                    onClick={actions.onOpenOrgSetup}
                  >
                    {model.orgSetupLabel ?? '前往组织设置'}
                  </Button>
                </div>
              ) : null}
              <fieldset className="group-new__members" aria-label="选择群成员">
                {model.rosterHint && <div className="group-new__org-setup">
                  <span className="group-new__org-hint">{model.rosterHint}</span>
                  {actions.onRefreshRoster && <Button size="sm" variant="secondary" disabled={locked}
                    onClick={actions.onRefreshRoster}>重新读取成员</Button>}
                </div>}
                {model.candidates.some(candidate => candidate.kind === 'agent') && (
                  <aside className="group-new__reception">
                    <strong>接待 Agent 如何加人？</strong>
                    <p>先将本机的 Agent 加为群成员。申请人打开与它的对话，在右上角「更多」里选「请它接待我加入服务群」。群创建者预批后，接待 Agent 需在 60 秒内完成加人。</p>
                  </aside>
                )}
                <MemberSelection searchLabel="成员" query={model.searchQuery} locked={locked}
                  selected={model.selectedItems.map(({ id, name, label }) => ({ id, label: id.startsWith('user:') ? label : name }))}
                  onSearch={model.candidates.length ? actions.onSearch : undefined} onToggle={actions.onToggle} />
                {model.candidates.length === 0 ? (
                  <div className="group-new__card">
                    <EmptyState title="还没有可加入的成员" />
                  </div>
                ) : model.visibleCandidates.length === 0 ? (
                  <div className="group-new__card">
                    <EmptyState
                      title="没有匹配的成员"
                      action={actions.onSearch ? { label: '清空搜索', onClick: () => actions.onSearch?.('') } : undefined}
                    />
                  </div>
                ) : (
                  <ul className="group-new__list">
                    {model.visibleCandidates.map((candidate) => (
                      <li key={candidate.id} className="group-new__member-row" data-candidate-id={candidate.id}>
                        <div className="group-new__member-info">
                          <Avatar subject={candidate.avatar} size={32} decorative />
                          <div className="group-new__member-text">
                            <span className="group-new__member-label">{candidate.kind === 'user' ? candidate.name : candidate.label}</span>
                            {candidate.blocked && <span className="group-new__member-meta">{candidate.blocked}</span>}
                            {candidate.attribution ? (
                              <span className="group-new__member-meta">{candidate.attribution}</span>
                            ) : null}
                          </div>
                        </div>
                        <Switch
                          label={candidate.label}
                          hideLabel
                          checked={candidate.checked}
                          disabled={locked || Boolean(candidate.blocked)}
                          onChange={(checked) => actions.onToggle(candidate.id, checked)}
                        />
                      </li>
                    ))}
                  </ul>
                )}
              </fieldset>
              {actions.onCreate || actions.onCancel ? (
                <div className="group-new__actions">
                  {actions.onCreate ? (
                    <Button
                      type="submit"
                      variant="primary"
                      loading={model.busy}
                      disabled={!model.canCreate}
                    >
                      创建群聊
                    </Button>
                  ) : null}
                  {actions.onCancel ? (
                    <Button
                      variant="secondary"
                      disabled={locked}
                      onClick={actions.onCancel}
                    >
                      取消
                    </Button>
                  ) : null}
                </div>
              ) : null}
            </form>
          )}
        </div>
      </ShellPage>
      {model.retryConfirmation && actions.onConfirmRetry && actions.onCancelRetry && (
        <ConfirmDialog open title="重试建群？" confirmLabel="确认重试" onConfirm={actions.onConfirmRetry} onCancel={actions.onCancelRetry}
          body={<>
            <p>群聊「{model.retryConfirmation.title}」</p>
            {model.retryConfirmation.organization && <p>组织「{model.retryConfirmation.organization}」</p>}
            <ul aria-label="已确认的成员">{model.retryConfirmation.members.map((name, i) => <li key={i}>{name}</li>)}</ul>
            <p>如果上次请求没有送达，这次将创建群聊。</p>
          </>} />
      )}
    </div>
  );
}
