/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §1.10, §2.2, §3.2 R5, §3.3 Q3, layer D):
 * - One directory hook serves both the sidebar recent list and the ⌘K search popover so neither duplicates
 *   conversation reads or disagrees on order, previews, unread counts or avatars.
 * - Conversation heads come from the connection's shared `ConnectedChatController`. Without `messageRead` the hook
 *   reports `unavailable` with no rows; a read-only connection (no `chatTargets`) lists its conversations (layer G).
 * - Previews and unread counts come only from `ports.unread` (`conversations.unread.list`). When that port is
 *   absent (or when there are no listed conversations), nothing is called and rows carry no preview or badge.
 *   A failed unread read keeps the last good summary rather than failing the directory.
 * - A person the directory does not name is looked up in the member list (`ports.people`), read only when needed
 *   (#1487, 2026-12-24).
 * - After an update of the daemon every read is refused until the GUI is reopened; the list then says so in
 *   place of its own error (#3009).
 * - Avatars resolve in one batch through `useAvatars` from `features/avatar`.
 */
import { useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { isDaemonUpdated, subscribeDaemonUpdated } from '../../../../client';
import type { SessionTarget } from '../../../../state/gui-view-model';
import { useAvatars } from '../../../avatar';
import { restricted, useDepartures } from '../departure/progress';
import { useSharedConnectedChat } from '../controller/shared-connected-chat';
import type { ConversationPorts } from '../ports';
import { usePeopleNames } from '../new/use-conversation-people';
import { unreadStore } from './unread-store';
import {
  recentRows,
  recentsViewModel,
  type RecentRow,
  type RecentsStatus,
} from './recents-view-model';

const DAEMON_UPDATED_NOTICE = 'mobe 已更新，请退出后重新打开。数据不受影响。';

const noSubscription = () => () => {};
const noSnapshot = () => null;
const noUnread = () => undefined;

export interface ConversationDirectoryInput {
  readonly capabilities: GuiCapabilities;
  readonly ports?: Pick<ConversationPorts, 'avatar' | 'unread' | 'people'>;
}

export interface ConversationDirectory {
  readonly status: RecentsStatus;
  readonly rows: readonly RecentRow[];
  readonly targets: readonly SessionTarget[];
  readonly error: string | null;
  readonly retry?: () => void;
}

/** Shared recent-conversation directory with optional unread/preview enrichment and batch avatars. */
export function useConversationDirectory({
  capabilities,
  ports,
}: ConversationDirectoryInput): ConversationDirectory {
  const controller = useSharedConnectedChat(capabilities);
  const { rows } = useDepartures(capabilities);
  const previous = useRef(rows);
  useEffect(() => {
    const restored = [...rows].some(([id, row]) => restricted(previous.current.get(id)) && !restricted(row));
    previous.current = rows;
    if (restored) void controller?.refreshDirectory();
  }, [rows, controller]);
  const source = useSyncExternalStore(
    controller?.subscribe ?? noSubscription,
    controller?.getSnapshot ?? noSnapshot,
  );
  const snapshot = useMemo(() => source && rows.size
    ? { ...source, groups: source.groups.filter(group => !restricted(rows.get(group.conversationId))) }
    : source, [rows, source]);
  const baseRows = useMemo(
    () => (snapshot ? recentRows(snapshot) : []),
    [snapshot],
  );
  const avatarKeys = useMemo(
    () => baseRows.map(row => row.avatar.key),
    [baseRows],
  );
  const avatars = useAvatars(ports?.avatar, avatarKeys);
  const unreadPort = ports?.unread;
  const store = useMemo(() => unreadPort ? unreadStore(unreadPort) : undefined, [unreadPort]);
  const effectiveUnread = useSyncExternalStore(store?.subscribe ?? noSubscription, store?.getSnapshot ?? noUnread);
  useEffect(() => { store?.setHeads(baseRows); }, [store, baseRows]);
  const names = usePeopleNames(ports?.people, snapshot);
  const view = useMemo(
    () => recentsViewModel(snapshot, null, 0, { unread: effectiveUnread, avatars, names }),
    [snapshot, effectiveUnread, avatars, names],
  );

  const updated = useSyncExternalStore(subscribeDaemonUpdated, isDaemonUpdated);

  return {
    status: view.status,
    rows: view.rows,
    targets: snapshot?.targets ?? [],
    error: updated ? DAEMON_UPDATED_NOTICE : view.error,
    retry: controller ? () => {
      if (snapshot?.status === 'ready' && snapshot.groupsUnknown) void controller.refreshDirectory();
      else void controller.retry();
    } : undefined,
  };
}
