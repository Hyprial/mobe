/**
 * Decision record (GUI rework P1 layer F, 2026-12-09; P1-plan §1.16, R9):
 * - The name comes from a group member read already held by the shared group admin controller (`user:<owner>`),
 *   then from `identity.users.list` by owner, and finally the owner itself. No method is added for this panel.
 * - #2429 (2026-12-24): an opaque account id is not a name; a person without one is 「联系人」.
 * - Presence lives in the organisation slice and is not exported this round, so no status row is drawn.
 */
import { useCallback, useMemo, useRef } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { defaultMobeLook } from '../../../../components/avatar';
import { useNotifyUnavailable } from '../../../../components/notifications';
import { readableName } from '../../../../lib/user-address';
import type { ObjectPanelSubject } from '../../../../state/routes';
import { avatarKey, useAvatar } from '../../../avatar';
import { useSharedGroupAdmin } from '../controller/shared-group-admin';
import { personName, useConversationPeople } from '../new/use-conversation-people';
import type { ConversationPorts } from '../ports';
import type { PersonPanelModel } from './group-panel-model';

export interface PersonPanelInput {
  readonly userId: string;
  readonly capabilities: GuiCapabilities;
  readonly ports: ConversationPorts | undefined;
  readonly openPanel: (subject: ObjectPanelSubject | null) => void;
}

export function usePersonPanel({ userId, capabilities, ports, openPanel }: PersonPanelInput) {
  const notify = useNotifyUnavailable();
  const notifyRef = useRef(notify);
  notifyRef.current = notify;
  const report = useCallback((subject: string, detail: Parameters<typeof notify>[1]) => notifyRef.current(subject, detail), []);
  const { snapshot } = useSharedGroupAdmin(capabilities.groupAdmin, report);
  const roster = useConversationPeople(ports?.people);
  const resolved = useAvatar(ports?.avatar, avatarKey({ kind: 'user', owner: userId }));

  const name = useMemo(() => {
    const memberId = `user:${userId}`;
    for (const entry of Object.values(snapshot.groups)) {
      const member = entry.detail?.members.find(row => row.memberId === memberId && readableName(row.displayName));
      if (member) return member.displayName;
    }
    const person = roster.rows.find(row => row.owner === userId);
    return (person && personName(person)) || readableName(userId) || '联系人';
  }, [snapshot.groups, roster.rows, userId]);

  const model: PersonPanelModel = {
    userId,
    name,
    avatar: { kind: 'person', name, image: resolved.image, look: resolved.look ?? defaultMobeLook(`user:${userId}`) },
    presence: null,
    rows: [],
  };
  return { model, actions: { onClose: () => openPanel(null) } };
}
