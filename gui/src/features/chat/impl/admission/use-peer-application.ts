/**
 * Whether the open direct conversation can ask its Agent to receive an application (#1307): the Agent is in the viewed
 * organisation's detail read and that read says it is another account's. Unknown ownership offers nothing.
 */
import type { GuiCapabilities } from '../../../../app/capabilities';
import type { ChatSubjectModel } from '../chat-view-model';
import { ownerName, useViewedOrgSelf } from '../new/peer-identity';
import { useConversationPeople } from '../new/use-conversation-people';
import type { ConversationPorts } from '../ports';
import type { Apply } from './Admission';

export interface PeerApplication {
  readonly via: Apply;
  readonly recipient: string;
  readonly name: string;
}

export function usePeerApplication({ capabilities, currentOrgId, subject, people }: {
  readonly capabilities: GuiCapabilities;
  readonly currentOrgId?: string | null;
  readonly subject: Omit<ChatSubjectModel, 'avatar'> | null | undefined;
  readonly people?: ConversationPorts['people'];
}): PeerApplication | undefined {
  const { org, detail } = useViewedOrgSelf(currentOrgId ?? null);
  const agentId = subject?.kind === 'direct' && subject.panel?.kind === 'agent' ? subject.panel.agentId : null;
  const agent = detail?.agents?.find(row => row.id === agentId && row.mine === false);
  const send = capabilities.groupAdmin?.admission;
  const { rows } = useConversationPeople(agent ? people : undefined);
  if (!org || !send || !subject || !agent?.chatTargetId) return undefined;
  return {
    via: { send, org, owner: ownerName(agent.ownerLabel, rows), machine: `设备 ${agent.machineLabel.slice(-4)}` },
    recipient: agent.chatTargetId,
    name: subject.title,
  };
}
