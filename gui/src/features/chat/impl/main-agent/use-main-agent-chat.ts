/**
 * Decision record (main-agent line S3a, 2026-12-20; journey A1, plan decision 9):
 * - Applies to a direct conversation whose peer is the main Agent (by address or agent id), whichever entry opened
 *   it, once the shared `agent.list` read has identified the main Agent. Every other conversation is returned
 *   unchanged. While that read is pending or failed the slot shows a read error and opens nothing (lead ruling
 *   2026-12-20); a conversation reached another way in that window behaves as an ordinary Agent conversation.
 * - The #1451 contact quick action stays local: in the identified main Agent conversation, text matching the
 *   contact-draft heading is not sent to the main Agent; it opens the contact picker, which stages the confirmed
 *   direct-message draft exactly as before. Other text is an ordinary message to the main Agent. On hand-off the
 *   main conversation's draft is cleared; returning from the picker keeps it.
 * - When the route names the main Agent but its conversation cannot open yet (for example the daemon does not list
 *   it as a deliverable target), only the harness prompt is shown, so the 运行 settings stay one step away.
 * - A main Agent without a harness shows 「给 <名字> 选一个 harness」 linking to its 运行 settings. Sending is not
 *   blocked here; the daemon decides what a message to a harness-less Agent does.
 * - 「给联系人发消息」 and 「新建群聊」 are quick actions of this conversation; the header's group shortcut is folded
 *   into them so it shows once.
 */
import { useState, useSyncExternalStore } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { usePageAvailable } from '../../../../app/page-availability';
import type { GuiRoute } from '../../../../state/routes';
import type { ConnectedChatController, RecapDraft } from '../../../chat-channels';
import type { ChatActions, ChatViewModel } from '../chat-view-model';
import { parseRecipient } from '../assistant/contact-draft';
import { usePersonDraftAvailable } from '../assistant/PersonPicker';
import { harnessPrompt, isMainTarget, type MainAgent } from './main-agent';
import { useMainAgent } from './use-main-agent';

export interface MainAgentContactDraft {
  readonly draft: string;
  readonly recap: RecapDraft;
  readonly automatic: boolean;
}

export interface MainAgentChat {
  readonly name: string;
  readonly harness: { readonly title: string; readonly label: string; readonly onOpen?: () => void } | null;
  readonly contactHint: boolean;
  readonly contact: MainAgentContactDraft | null;
  readonly onContact?: () => void;
  readonly onNewGroup?: () => void;
  readonly onContactBack: () => void;
  readonly onContactOpen: (route: GuiRoute) => void;
}

interface Chat {
  readonly model: ChatViewModel;
  readonly actions: ChatActions;
}

const NO_RECAP: RecapDraft = { enabled: false, tags: '' };
const noSubscription = () => () => {};
const noSnapshot = () => null;

function harnessOf(agent: MainAgent, navigate?: (route: GuiRoute) => void): MainAgentChat['harness'] {
  return agent.needsHarness ? {
    ...harnessPrompt(agent.name),
    onOpen: navigate ? () => navigate({ page: 'agent-edit', agentId: agent.agentId, tab: 'run' }) : undefined,
  } : null;
}

function unopened(agent: MainAgent, navigate?: (route: GuiRoute) => void): MainAgentChat {
  return { name: agent.name, harness: harnessOf(agent, navigate), contactHint: false, contact: null,
    onContactBack: () => {}, onContactOpen: () => {} };
}

export function useMainAgentChat<T extends Chat>(chat: T, { capabilities, controller, navigate, routeTarget }: {
  readonly capabilities: GuiCapabilities;
  readonly routeTarget?: string;
  readonly controller: ConnectedChatController | null;
  readonly navigate: (route: GuiRoute) => void;
}): T & { readonly mainAgent?: MainAgentChat } {
  const main = useMainAgent(capabilities);
  const snapshot = useSyncExternalStore(controller?.subscribe ?? noSubscription, controller?.getSnapshot ?? noSnapshot);
  const editAvailable = usePageAvailable('agent-edit');
  const groupAvailable = usePageAvailable('group-new');
  const personAvailable = usePersonDraftAvailable();
  const [contact, setContact] = useState<(MainAgentContactDraft & { readonly key: string }) | null>(null);
  const subject = chat.model.subject;
  const target = subject?.kind === 'direct' ? snapshot?.activeTargetId : null;
  const panelAgent = subject?.kind === 'direct' && subject.panel?.kind === 'agent' ? subject.panel.agentId : null;
  const agent = main.status === 'ready' && isMainTarget(main.agent, target, panelAgent) ? main.agent : null;
  const routed = main.status === 'ready' && !subject && isMainTarget(main.agent, routeTarget) ? main.agent : null;
  if (routed) return { ...chat, mainAgent: unopened(routed, editAvailable ? navigate : undefined) };
  if (!agent || !subject) return chat;

  const key = `${agent.agentId}:${subject.id}`;
  const recap = chat.model.composer.recapDraft ?? NO_RECAP;
  const send = chat.actions.onSend;
  const mainAgent: MainAgentChat = {
    name: agent.name,
    harness: harnessOf(agent, editAvailable ? navigate : undefined),
    contactHint: personAvailable,
    contact: contact?.key === key ? contact : null,
    onContact: personAvailable
      ? () => setContact({ key, draft: chat.model.composer.draft, recap, automatic: false })
      : undefined,
    onNewGroup: groupAvailable ? () => navigate({ page: 'group-new' }) : undefined,
    onContactBack: () => setContact(null),
    onContactOpen: (route) => {
      if (route.page === 'chat') {
        controller?.setDraft(agent.uri, '');
        controller?.setRecapDraft(agent.uri, NO_RECAP);
      }
      setContact(null);
      navigate(route);
    },
  };
  return {
    ...chat,
    actions: {
      ...chat.actions,
      onNewGroup: undefined,
      onSend: send ? (text, options) => {
        if (parseRecipient(text)) setContact({ key, draft: text, recap, automatic: true });
        else send(text, options);
      } : undefined,
    },
    mainAgent,
  };
}
