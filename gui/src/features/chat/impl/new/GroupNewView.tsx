/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.12, §2.2, §2.3, layer E):
 * - Pure new-group page framed by `ShellPage title="新建群聊"` with root `data-page="group-new"`.
 * - Name row carries placeholder 「例如：网络架构讨论」 and caps input at 200 characters (§1.15).
 * - Member section renders each candidate as `名 · Agent` or `名` paired with the shared `Switch` primitive.
 * - Without candidates, shows 「还没有可加入的成员」 and disables 「创建群聊」.
 * - Unknown creation result stays in place as a warning `Notice` with a 「重试」 button that replays the same key.
 */
import { useId, type FormEvent } from 'react';
import { Avatar } from '../../../../components/avatar';
import { Button, EmptyState, ErrorState, LoadingState, Notice, Switch } from '../../../../components/primitives';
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
              ) : null}
              <div className="group-new__name-card">
                <label className="group-new__name-label" htmlFor={nameId}>群聊名称</label>
                <input
                  id={nameId}
                  className="group-new__name-input"
                  type="text"
                  value={model.name}
                  maxLength={GROUP_TITLE_MAX_LENGTH}
                  disabled={model.busy || model.unknown !== null}
                  placeholder="例如：网络架构讨论"
                  onChange={(event) => actions.onName(event.target.value)}
                />
              </div>
              <fieldset className="group-new__members">
                <legend className="group-new__section-title">成员</legend>
                {model.candidates.length === 0 ? (
                  <div className="group-new__card">
                    <EmptyState title="还没有可加入的成员" />
                  </div>
                ) : (
                  <ul className="group-new__list">
                    {model.candidates.map((candidate) => (
                      <li key={candidate.id} className="group-new__member-row" data-candidate-id={candidate.id}>
                        <div className="group-new__member-info">
                          <Avatar subject={candidate.avatar} size={32} decorative />
                          <span className="group-new__member-label">{candidate.label}</span>
                        </div>
                        <Switch
                          label={candidate.label}
                          hideLabel
                          checked={candidate.checked}
                          disabled={model.busy || model.unknown !== null}
                          onChange={(checked) => actions.onToggle(candidate.id, checked)}
                        />
                      </li>
                    ))}
                  </ul>
                )}
              </fieldset>
              {actions.onCreate ? (
                <div className="group-new__actions">
                  <Button
                    type="submit"
                    variant="primary"
                    loading={model.busy}
                    disabled={!model.canCreate}
                  >
                    创建群聊
                  </Button>
                </div>
              ) : null}
            </form>
          )}
        </div>
      </ShellPage>
    </div>
  );
}
