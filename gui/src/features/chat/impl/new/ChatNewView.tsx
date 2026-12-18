/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.2, §2.2, §2.3, layer E):
 * - Target-picker page framed by `ShellPage title="新对话"` with root `data-page="chat-new"`.
 * - No composer and no suggestion chips here (owner of P1, 2026-12-09): picking a deliverable target navigates to
 *   `{ page: 'chat', targetUri }`, where `ChatView` presents the empty state and chips.
 * - Loading, error (with retry), empty (no deliverable target) and unavailable states use shared primitives only.
 */
import { Avatar } from '../../../../components/avatar';
import { EmptyState, ErrorState, ListRow, LoadingState } from '../../../../components/primitives';
import { ShellPage } from '../../../../components/shell';
import type { ChatNewActions, ChatNewViewModel } from './new-view-model';
import { ApplyForGroup } from '../admission/Admission';
import './new.css';

export interface ChatNewViewProps {
  readonly model: ChatNewViewModel;
  readonly actions: ChatNewActions;
}

export function ChatNewView({ model, actions }: ChatNewViewProps) {
  return (
    <div className="chat-entry-page" data-page="chat-new" data-chat-new-status={model.status}>
      <ShellPage title="选择对话对象" onBack={actions.onBack}>
        <div className="chat-entry-page__content">
          {model.status === 'unavailable' ? (
            <EmptyState title="当前连接不能发起新对话" />
          ) : model.status === 'loading' ? (
            <LoadingState title="正在读取可对话的对象" />
          ) : model.status === 'error' ? (
            <ErrorState
              title="对话对象读取失败"
              message={model.error ?? '暂时读不到可对话的对象。'}
              retryable={actions.onRetry !== undefined}
              onRetry={actions.onRetry}
            />
          ) : model.status === 'empty' ? (
            <EmptyState title="没有可对话的对象" />
          ) : (
            <div className="chat-new__section">
              <ul className="chat-new__list">
                {model.targets.map((target) => {
                  const via = actions.applicationFor?.(target.id);
                  return (
                  <li key={target.id} data-target-id={target.id} className="chat-new__target">
                    <ListRow
                      title={target.title}
                      subtitle={via ? `${via.owner} 的 Agent · 设备 ${via.machine}` : target.role ?? (target.kind === 'agent' ? 'Agent' : undefined)}
                      leading={<Avatar subject={target.avatar} size={36} decorative />}
                      onClick={() => actions.onPickTarget(target.id)}
                    />
                    {via && <ApplyForGroup key={via.org} via={via} recipient={target.id} name={target.title} />}
                  </li>
                  );
                })}
              </ul>
            </div>
          )}
        </div>
      </ShellPage>
    </div>
  );
}
