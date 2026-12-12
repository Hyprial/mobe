/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.12, §2.2, §2.3, layer E):
 * - Pure new-group page framed by `ShellPage title="新建群聊"` with root `data-page="group-new"`.
 * - Name row carries placeholder 「例如：网络架构讨论」 and caps input at 200 characters (§1.15).
 * - Member section renders each candidate as `名 · Agent` or `名` paired with the shared `Switch` primitive.
 * - Without candidates, shows 「还没有可加入的成员」 and disables 「创建群聊」.
 * - Unknown creation result stays in place as a warning `Notice` with a 「重试」 button that replays the same key.
 * - DEV-UI-04 (2026-12-12): adds member search, search-independent selected summary with count and chips,
 *   factual owner/device attribution per candidate, organization setup navigation preserving scoped drafts,
 *   explicit cancel, and in-place rejection detail (including cross-owner refusal).
 */
import { useId, type FormEvent } from 'react';
import { Avatar } from '../../../../components/avatar';
import { Button, Chip, EmptyState, ErrorState, LoadingState, Notice, Switch } from '../../../../components/primitives';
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
  const searchId = useId();
  const locked = model.busy || model.unknown !== null;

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
              {model.unknown ? (
                <Notice
                  tone="warning"
                  action={actions.onRetryCreate
                    ? { label: '重试', onClick: actions.onRetryCreate, disabled: model.busy }
                    : undefined}
                  onDismiss={actions.onDismissCreate}
                  dismissLabel="放弃"
                >
                  {model.unknown.message}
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
                <legend className="group-new__section-title">成员</legend>
                {model.candidates.length > 0 && actions.onSearch ? (
                  <div className="group-new__search">
                    <label className="group-new__search-label" htmlFor={searchId}>搜索成员</label>
                    <input
                      id={searchId}
                      className="ui-input group-new__search-input"
                      type="search"
                      value={model.searchQuery}
                      disabled={locked}
                      placeholder="按名称、属主或设备搜索"
                      onChange={(event) => actions.onSearch?.(event.target.value)}
                    />
                  </div>
                ) : null}
                <div className="group-new__selected" role="region" aria-label="已选成员">
                  <span className="group-new__selected-count" role="status">已选 {model.selectedItems.length} 位</span>
                  {model.selectedItems.length > 0 ? (
                    <div className="group-new__chips">
                      {model.selectedItems.map((item) => (
                        <Chip
                          key={item.id}
                          label={item.name}
                          onRemove={locked ? undefined : () => actions.onToggle(item.id, false)}
                        />
                      ))}
                    </div>
                  ) : null}
                </div>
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
                            <span className="group-new__member-label">{candidate.label}</span>
                            {candidate.attribution ? (
                              <span className="group-new__member-meta">{candidate.attribution}</span>
                            ) : null}
                          </div>
                        </div>
                        <Switch
                          label={candidate.label}
                          hideLabel
                          checked={candidate.checked}
                          disabled={locked}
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
    </div>
  );
}
