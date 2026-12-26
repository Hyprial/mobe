/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §2.3, §2.7, layer D):
 * - The recent list is the phone home and the desktop sidebar list. It renders the view model only; the connected
 *   wrapper reads `useConversationDirectory` so the list, search popover and open chat share one directory read.
 * - Each row represents one conversation object. It shows the newest conversation's avatar, name, time and
 *   optional preview subtitle (`名：文本` for groups, `还没有消息` when empty). Its unread badge sums all
 *   conversations in the object, with 0 hidden by `ListRow`. Without the `unread` port, neither preview nor badge is
 *   drawn.
 * - Opening a row navigates to the newest `chat.conversationId`; the chat page follows the route and exposes the
 *   object's other direct conversations through its existing tabs.
 * - Loading, failure (with retry) and empty states are explicit. Without the chat ports nothing is rendered.
 * - (main-agent S3a, 2026-12-20) The main Agent is pinned in the identity slot above, so its direct rows are left
 *   out here by address or agent id; a list holding only those rows is empty. Search still finds them.
 * - Both populated and empty lists offer the `新建` action only when the shell supplies onNew.
 */
import type { GuiCapabilities } from '../../../../app/capabilities';
import { Avatar } from '../../../../components/avatar';
import { Button, EmptyState, ErrorState, ListRow, LoadingState } from '../../../../components/primitives';
import { processing, restricted, useDepartures, type Departure } from '../departure/progress';
import type { ConversationPorts } from '../ports';
import {
  recentAvatarSubject,
  recentTime,
  type RecentsActions,
  type RecentsViewModel,
} from './recents-view-model';
import { useConversationDirectory } from './use-conversation-directory';
import { withoutMainAgent } from '../main-agent/main-agent';
import { useMainAgent } from '../main-agent/use-main-agent';
import './recents.css';

function RecentHeading() {
  return (
    <div className="recents__heading">
      <h2>最近</h2>
    </div>
  );
}

function RecentAction({ onNew }: { readonly onNew?: () => void }) {
  if (!onNew) return null;
  return (
    <div className="recents__new">
      <Button variant="ghost" size="compact" aria-label="新建对话" onClick={onNew}>新建</Button>
    </div>
  );
}

function RecentHeader({ onNew }: { readonly onNew?: () => void }) {
  return <><RecentHeading /><RecentAction onNew={onNew} /></>;
}

export function RecentsView({ model, actions, progress = [] }: {
  readonly model: RecentsViewModel; readonly actions: RecentsActions; readonly progress?: readonly Departure[];
}) {
  if (model.status === 'unavailable') return null;
  if (!progress.length && model.status === 'loading') {
    return <div className="recents" data-recents="loading"><RecentHeader onNew={actions.onNew} /><LoadingState title="正在读取对话" /></div>;
  }
  if (!progress.length && (model.status === 'error' || model.status === 'unconfirmed')) {
    return (
      <div className="recents" data-recents={model.status}>
        <RecentHeader onNew={actions.onNew} />
        <ErrorState title={model.status === 'unconfirmed' ? '对话列表尚未确认' : '对话列表读取失败'}
          message={model.error ?? '对话目录暂时读不到。'}
          retryable={actions.onRetry !== undefined} onRetry={actions.onRetry} />
      </div>
    );
  }
  if (!progress.length && model.status === 'empty') {
    return (
      <div className="recents" data-recents="empty">
        <RecentHeader onNew={actions.onNew} />
        <EmptyState title="还没有对话" />
      </div>
    );
  }
  return (
    <nav className="recents" data-recents="ready" aria-label="最近对话">
      <RecentHeader onNew={actions.onNew} />
      {model.error && <div className="recents__error">
        <span role="status">{model.error}</span>
        {actions.onRetry && <Button variant="ghost" onClick={actions.onRetry}>重新读取会话列表</Button>}
      </div>}
      <ul className="recents__list">
        {progress.map(row => (
          <li key={row.item.conversationId} data-conversation-id={row.item.conversationId}>
            <ListRow title={processing(row) ? '退出处理中' : '暂时无法访问'}
              subtitle={row.item.conversationId} selected={row.item.conversationId === model.selectedId}
              onClick={() => actions.onOpen(row.item.conversationId)} />
          </li>
        ))}
        {model.rows.map(row => (
          <li key={`${row.kind}:${row.objectId}`} data-object-id={row.objectId} data-conversation-id={row.conversationId}>
            <ListRow
              title={row.title}
              subtitle={row.preview ?? undefined}
              meta={recentTime(row.lastMessageAtMs, model.now)}
              badge={row.unread}
              leading={<Avatar subject={recentAvatarSubject(row)} size={36} decorative />}
              selected={model.selectedId !== null && row.conversationIds.includes(model.selectedId)}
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
  readonly ports?: Pick<ConversationPorts, 'avatar' | 'unread' | 'people'>;
  readonly selectedId: string | null;
  readonly onOpen: (conversationId: string) => void;
  readonly onNew?: () => void;
}) {
  const directory = useConversationDirectory({ capabilities, ports });
  const main = useMainAgent(capabilities);
  const departures = useDepartures(capabilities);
  const progress = [...departures.rows.values()].filter(row =>
    restricted(row) && row.item.phase !== 'left' && row.item.phase !== 'removed');
  if (directory.status === 'unavailable') return null;
  const rows = withoutMainAgent(directory.rows, main.status === 'ready' ? main.agent : null);
  const emptied = directory.status === 'ready' && rows.length === 0;
  const model: RecentsViewModel = {
    status: emptied ? (directory.error ? 'unconfirmed' : 'empty') : directory.status,
    rows,
    selectedId,
    error: directory.error,
    now: Date.now(),
  };
  return <RecentsView model={model} progress={progress} actions={{ onOpen, onNew, onRetry: directory.retry }} />;
}
