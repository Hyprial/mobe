/**
 * Decision record (#1896, 2026-12-23):
 * - Observes authoritative group history messages for the currently open group and triggers a background
 *   member refresh (`groupAdmin.loadMembers(groupId, { background: true })`) whenever a new `membershipEvent`
 *   record arrives after the initial load (without matching localized copy, since `created` is the earliest
 *   record and already enters the initial baseline, and an extra background read is harmless).
 * - Baseline seeding on the first ready history snapshot prevents re-reading for existing historical records,
 *   and comparing against the oldest baseline message order prevents `loadMore` older pages from triggering.
 * - Consecutive membership events within `MEMBER_CHANGE_REFRESH_COALESCE_MS` are coalesced into one
 *   background read. Normal messages arriving during the coalesce window do not cancel the pending refresh;
 *   switching groups, changing `groupAdmin`, or unmounting cancels it immediately.
 * - Trade-off for closed panels vs never-loaded groups: only groups that already have an entry in
 *   `groupAdmin.getSnapshot().groups` are refreshed. Once members have been read (e.g. panel opened and
 *   closed, group created, `@` mentions opened, or recap loaded), cached members and counts stay fresh even
 *   while the panel is closed; groups whose members were never read do not incur extra `conversations.get`
 *   requests (and opening their panel later reads fresh members directly).
 * - (#1892, 2026-12-24) A group list notice also refreshes the open group's members, under the same rules: only
 *   members read before, one read per window shared with membership records. It covers changes that leave no new
 *   record in the open history. The watch is held for the connection, not per group, so switching groups does not
 *   read by itself.
 * - No resident polling is added (`d-gui-push-polls`).
 */
import { useCallback, useEffect, useRef } from 'react';
import type { GroupAdminController } from '../../../chat-channels';
import type { ConversationMessage } from '../../../../state/gui-view-model';

export const MEMBER_CHANGE_REFRESH_COALESCE_MS = 150;

interface MessageOrderKey {
  readonly createdAt: string;
  readonly id: string;
}

interface GroupSeenState {
  readonly ids: Set<string>;
  oldest: MessageOrderKey | null;
}

interface PendingRefresh {
  readonly groupId: string;
  readonly timer: number;
  readonly eventIds: string[];
}

export interface MemberChangeRefreshInput {
  readonly groupId: string | null;
  readonly historyStatus: 'loading' | 'ready' | 'error' | 'unread' | undefined;
  readonly membershipStatus: 'not-member' | 'not-found' | 'removed' | undefined;
  readonly messages: readonly ConversationMessage[] | undefined;
  readonly groupAdmin: GroupAdminController | null;
  readonly watchGroupList?: (notify: () => void) => () => void;
}

function orderKeyOf(message: ConversationMessage): MessageOrderKey {
  return { createdAt: message.createdAt ?? '', id: message.id };
}

function isOlderThan(message: ConversationMessage, baseline: MessageOrderKey): boolean {
  const createdAt = message.createdAt ?? '';
  const diff = createdAt.localeCompare(baseline.createdAt);
  if (diff !== 0) return diff < 0;
  return message.id.localeCompare(baseline.id) < 0;
}

export function useMemberChangeRefresh({
  groupId,
  historyStatus,
  membershipStatus,
  messages,
  groupAdmin,
  watchGroupList,
}: MemberChangeRefreshInput): void {
  const seenByGroup = useRef(new Map<string, GroupSeenState>());
  const pendingRef = useRef<PendingRefresh | null>(null);
  const trackedAdmin = useRef<GroupAdminController | null>(groupAdmin);

  if (trackedAdmin.current !== groupAdmin) {
    trackedAdmin.current = groupAdmin;
    seenByGroup.current.clear();
  }

  const schedule = useCallback((target: string, admin: GroupAdminController, arrived: readonly string[]) => {
    if (admin.getSnapshot().groups[target] === undefined) return;
    const current = pendingRef.current;
    const eventIds = current && current.groupId === target ? [...current.eventIds, ...arrived] : [...arrived];
    if (current) window.clearTimeout(current.timer);
    const timer = window.setTimeout(() => {
      pendingRef.current = null;
      if (admin.getSnapshot().groups[target] === undefined) return;
      void admin.loadMembers(target, { background: true });
    }, MEMBER_CHANGE_REFRESH_COALESCE_MS);
    pendingRef.current = { groupId: target, timer, eventIds };
  }, []);

  const open = useRef({ groupId, groupAdmin });
  open.current = { groupId, groupAdmin };
  useEffect(() => watchGroupList?.(() => {
    const { groupId: target, groupAdmin: admin } = open.current;
    if (target && admin) schedule(target, admin, []);
  }), [watchGroupList, schedule]);

  useEffect(() => () => {
    const pending = pendingRef.current;
    if (!pending) return;
    window.clearTimeout(pending.timer);
    pendingRef.current = null;
    const seen = seenByGroup.current.get(pending.groupId);
    if (seen) {
      for (const id of pending.eventIds) seen.ids.delete(id);
    }
  }, [groupId, groupAdmin]);

  useEffect(() => {
    if (!groupId || !groupAdmin || historyStatus !== 'ready' || membershipStatus || !messages) return;
    const existing = seenByGroup.current.get(groupId);
    if (!existing) {
      const ids = new Set<string>();
      for (const message of messages) {
        if (message.membershipEvent) ids.add(message.id);
      }
      seenByGroup.current.set(groupId, {
        ids,
        oldest: messages.length > 0 ? orderKeyOf(messages[0]) : null,
      });
      return;
    }

    const newlyArrived: string[] = [];
    for (const message of messages) {
      if (!message.membershipEvent || existing.ids.has(message.id)) continue;
      existing.ids.add(message.id);
      if (existing.oldest && isOlderThan(message, existing.oldest)) continue;
      newlyArrived.push(message.id);
    }

    if (existing.oldest === null && messages.length > 0) {
      existing.oldest = orderKeyOf(messages[0]);
    }
    if (newlyArrived.length === 0) return;
    schedule(groupId, groupAdmin, newlyArrived);
  }, [groupId, groupAdmin, historyStatus, membershipStatus, messages, schedule]);
}
