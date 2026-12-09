/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §2.7):
 * - The recent list is the phone home and the desktop sidebar list. It renders the view model only; the connected
 *   wrapper reads the connection's shared chat controller, so the list and the open chat never disagree.
 * - Opening a row navigates to `chat.conversationId`; the chat page follows the route.
 * - Loading, failure (with retry) and empty states are explicit. Without the chat ports (preview, fixture) nothing
 *   is rendered rather than a list that cannot be real.
 * - 新对话 in the empty state appears only when the caller passes `onNew`, i.e. when the shell offers chat-new.
 */
import { useSyncExternalStore } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { Avatar, defaultMobeLook, type AvatarSubject } from '../../../../components/avatar';
import { EmptyState, ErrorState, ListRow, LoadingState } from '../../../../components/primitives';
import { useSharedConnectedChat } from '../controller/shared-connected-chat';
import {
  recentTime,
  recentsViewModel,
  type RecentRow,
  type RecentsActions,
  type RecentsViewModel,
} from './recents-view-model';

function avatarSubject(row: RecentRow): AvatarSubject {
  if (row.avatar.kind === 'group') return { kind: 'group', name: row.title, members: [] };
  return { kind: row.avatar.kind, name: row.title, look: defaultMobeLook(row.avatar.stableId) };
}

export function RecentsView({ model, actions }: { readonly model: RecentsViewModel; readonly actions: RecentsActions }) {
  if (model.status === 'unavailable') return null;
  if (model.status === 'loading') {
    return <div className="recents" data-recents="loading"><LoadingState title="正在读取对话" /></div>;
  }
  if (model.status === 'error') {
    return (
      <div className="recents" data-recents="error">
        <ErrorState title="对话列表读取失败" message={model.error ?? '对话目录暂时读不到。'}
          retryable={actions.onRetry !== undefined} onRetry={actions.onRetry} />
      </div>
    );
  }
  if (model.status === 'empty') {
    return (
      <div className="recents" data-recents="empty">
        <EmptyState title="还没有对话"
          action={actions.onNew ? { label: '新对话', onClick: actions.onNew } : undefined} />
      </div>
    );
  }
  return (
    <nav className="recents" data-recents="ready" aria-label="最近对话">
      <ul className="recents__list">
        {model.rows.map(row => (
          <li key={row.conversationId} data-conversation-id={row.conversationId}>
            <ListRow
              title={row.title}
              meta={recentTime(row.lastMessageAtMs, model.now)}
              leading={<Avatar subject={avatarSubject(row)} size={36} decorative />}
              selected={row.conversationId === model.selectedId}
              onClick={() => actions.onOpen(row.conversationId)}
            />
          </li>
        ))}
      </ul>
    </nav>
  );
}

/** The recent list of the connection's shared chat controller; null without the chat ports. */
export function ConnectedRecents({
  capabilities,
  selectedId,
  onOpen,
  onNew,
}: {
  readonly capabilities: GuiCapabilities;
  readonly selectedId: string | null;
  readonly onOpen: (conversationId: string) => void;
  readonly onNew?: () => void;
}) {
  const controller = useSharedConnectedChat(capabilities);
  if (!controller) return null;
  return <ControllerRecents controller={controller} selectedId={selectedId} onOpen={onOpen} onNew={onNew} />;
}

function ControllerRecents({
  controller,
  selectedId,
  onOpen,
  onNew,
}: {
  readonly controller: NonNullable<ReturnType<typeof useSharedConnectedChat>>;
  readonly selectedId: string | null;
  readonly onOpen: (conversationId: string) => void;
  readonly onNew?: () => void;
}) {
  const snapshot = useSyncExternalStore(controller.subscribe, controller.getSnapshot);
  const model = recentsViewModel(snapshot, selectedId, Date.now());
  return <RecentsView model={model} actions={{ onOpen, onNew, onRetry: () => { void controller.retry(); } }} />;
}
