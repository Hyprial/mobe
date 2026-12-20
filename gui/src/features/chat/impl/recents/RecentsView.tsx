/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §2.3, §2.7, layer D):
 * - The recent list is the phone home and the desktop sidebar list. It renders the view model only; the connected
 *   wrapper reads `useConversationDirectory` so the list, search popover and open chat share one directory read.
 * - Each row shows avatar, name, time, optional preview subtitle (`名：文本` for groups, `还没有消息` when empty)
 *   and optional unread badge (0 is hidden by `ListRow`). Without the `unread` port, neither preview nor badge is
 *   drawn.
 * - Opening a row navigates to `chat.conversationId`; the chat page follows the route.
 * - Loading, failure (with retry) and empty states are explicit. Without the chat ports nothing is rendered.
 * - Both populated and empty lists offer the target picker only when the shell supplies onNew.
 */
import type { GuiCapabilities } from '../../../../app/capabilities';
import { Avatar } from '../../../../components/avatar';
import { Button, EmptyState, ErrorState, ListRow, LoadingState } from '../../../../components/primitives';
import type { ConversationPorts } from '../ports';
import {
  recentAvatarSubject,
  recentTime,
  type RecentsActions,
  type RecentsViewModel,
} from './recents-view-model';
import { useConversationDirectory } from './use-conversation-directory';
import './recents.css';

function RecentHeading({ onNew }: { readonly onNew?: () => void }) {
  return (
    <div className="recents__heading">
      <h2>最近</h2>
      {onNew && <Button variant="ghost" size="compact" aria-label="选择对话对象" onClick={onNew}>选择对话对象</Button>}
    </div>
  );
}

export function RecentsView({ model, actions }: { readonly model: RecentsViewModel; readonly actions: RecentsActions }) {
  if (model.status === 'unavailable') return null;
  if (model.status === 'loading') {
    return <div className="recents" data-recents="loading"><RecentHeading onNew={actions.onNew} /><LoadingState title="正在读取对话" /></div>;
  }
  if (model.status === 'error' || model.status === 'unconfirmed') {
    return (
      <div className="recents" data-recents={model.status}>
        <RecentHeading onNew={actions.onNew} />
        <ErrorState title={model.status === 'unconfirmed' ? '对话列表尚未确认' : '对话列表读取失败'}
          message={model.error ?? '对话目录暂时读不到。'}
          retryable={actions.onRetry !== undefined} onRetry={actions.onRetry} />
      </div>
    );
  }
  if (model.status === 'empty') {
    return (
      <div className="recents" data-recents="empty">
        <RecentHeading onNew={actions.onNew} />
        <EmptyState title="还没有对话" />
      </div>
    );
  }
  return (
    <nav className="recents" data-recents="ready" aria-label="最近对话">
      <RecentHeading onNew={actions.onNew} />
      {model.error && <div className="recents__error">
        <span role="status">{model.error}</span>
        {actions.onRetry && <Button variant="ghost" onClick={actions.onRetry}>重新读取会话列表</Button>}
      </div>}
      <ul className="recents__list">
        {model.rows.map(row => (
          <li key={row.conversationId} data-conversation-id={row.conversationId}>
            <ListRow
              title={row.title}
              subtitle={row.hasPreview ? row.preview ?? undefined : row.fallbackSubtitle ?? row.preview ?? undefined}
              meta={recentTime(row.lastMessageAtMs, model.now)}
              badge={row.unread}
              leading={<Avatar subject={recentAvatarSubject(row)} size={36} decorative />}
              selected={row.conversationId === model.selectedId}
              onClick={() => actions.onOpen(row.conversationId)}
            />
          </li>
        ))}
      </ul>
    </nav>
  );
}

/** The recent list backed by the shared conversation directory; null without the chat ports. */
export function ConnectedRecents({
  capabilities,
  ports,
  selectedId,
  onOpen,
  onNew,
}: {
  readonly capabilities: GuiCapabilities;
  readonly ports?: Pick<ConversationPorts, 'avatar' | 'unread'>;
  readonly selectedId: string | null;
  readonly onOpen: (conversationId: string) => void;
  readonly onNew?: () => void;
}) {
  const directory = useConversationDirectory({ capabilities, ports });
  if (directory.status === 'unavailable') return null;
  const model: RecentsViewModel = {
    status: directory.status,
    rows: directory.rows,
    selectedId,
    error: directory.error,
    now: Date.now(),
  };
  return <RecentsView model={model} actions={{ onOpen, onNew, onRetry: directory.retry }} />;
}
