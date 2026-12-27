/**
 * Decision record (#2907, 2026-12-25):
 * - The Agents of the open conversation whose program is not at its input box, from this device's directory: the peer of
 *   a direct chat, or the members of a group. Sending stays possible, because messages wait for the answer.
 * - A group names each Agent that needs the user, and says nothing about one that only starts. Its member list is read
 *   only when some local Agent needs the user. Agents of other devices are not in this directory.
 */
import { useEffect, useSyncExternalStore } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { useWaitingDirectory, type WaitingAgent } from '../../../agents';
import type { ConnectedChatController, GroupAdminPort } from '../../../chat-channels';
import type { ChatViewModel } from '../chat-view-model';
import { useSharedGroupAdmin } from '../controller/shared-group-admin';

const noSubscription = () => () => {};
const noSnapshot = () => null;

export function useWaitingMembers(model: ChatViewModel, { capabilities, controller, routeTarget, report }: {
  readonly capabilities: GuiCapabilities;
  readonly controller: ConnectedChatController | null;
  readonly routeTarget?: string;
  readonly report: NonNullable<GroupAdminPort['reportUnavailable']>;
}): readonly WaitingAgent[] {
  const waiting = useWaitingDirectory(capabilities.agents);
  const chat = useSyncExternalStore(controller?.subscribe ?? noSubscription, controller?.getSnapshot ?? noSnapshot);
  const { controller: groupAdmin, snapshot } = useSharedGroupAdmin(capabilities.groupAdmin, report);
  const { subject, membership } = model;
  const group = subject?.kind === 'group' && (membership === null || membership === 'member') ? subject.id : null;
  const asked = waiting.some((agent) => agent.needsUser);
  useEffect(() => {
    if (group && asked) void groupAdmin?.ensureMembersLoaded(group);
  }, [group, asked, groupAdmin]);
  if (group) {
    const members = snapshot.groups[group]?.detail?.members ?? [];
    return waiting.filter((agent) => agent.needsUser && members.some((member) => member.memberId === agent.agentId));
  }
  if (subject?.kind === 'group') return [];
  const target = subject ? chat?.activeTargetId : routeTarget;
  const agentId = subject?.panel?.kind === 'agent' ? subject.panel.agentId : null;
  return waiting.filter((agent) => agent.agentId === agentId || agent.uri === target);
}
