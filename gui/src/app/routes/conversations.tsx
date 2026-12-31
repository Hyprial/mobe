/**
 * Decision record (GUI rework F, 2026-12-08; owner slice P1):
 * - Pages chat, chat-new and group-new share the connection's capabilities. The new-chat picker opens a target
 *   route, not a local conversation; the group form is offered only when the daemon serves group creation.
 * - `available.chat` keeps the old rule for entry points only: chat is the default route and is never
 *   replaced by a fallback (P1-F8), so the page always renders and shows its own empty state without a port.
 *   A control that opens a chat (the Agent detail's 开始对话) asks `usePageAvailable('chat')` and is absent when
 *   no composition can start a conversation.
 * - P1 owns this file from here: search popover, group/person panels, mobe card and recents go here.
 * - (P1, 2026-12-09; P1-plan §2.7) The connected chat page gets the shell route and `navigate`: the route names
 *   the open conversation and in-page selections navigate. The sidebar recents slot lists the same shared
 *   controller's conversations; selecting a row navigates to `chat.conversationId`.
 * - (P1 layer A, 2026-12-09; P1-plan §2.1, §2.6) A connection with the chat ports renders the new `ChatView` through
 *   `useChatController`; the route component holds no logic. The module's ports come from `createConversationPorts`
 *   (avatars through the shared loader).
 * - (P1 layer F, 2026-12-09; P1-plan §1.13–§1.16) This module owns the group and person object panels; the agent
 *   panel stays with the agents slice. The group panel offers 更换头像 only where the avatar page is available.
 * - (P1 layer G, 2026-12-09; P1-plan §2.5, §2.6) The old chat pages (fixture reducer page, live and contract
 *   runtime page, connected page, read-only reader) are deleted, so every composition renders the one `ChatView`.
 *   Whether a connection can chat is read from its ports alone, never from a composition flag: the page renders
 *   for every composition and shows its own notice without a port; `available.chat` and the recents read the
 *   same ports.
 * - (main-agent S3a, 2026-12-20; journey A1) The identity slot is the main Agent and opens its conversation; it
 *   reads the same ports as recents. The local engine-setup dialog that hung off the old card is gone, so this
 *   module no longer creates the provider-accounts port (the device settings route keeps its own).
 * - (P1 layer C) Until the viewed-organisation selector is exported, recap publishing uses the same shell
 *   organisation choice as the feed page; without an explicit choice the daemon selects the destination.
 * - (#2241, 2026-12-23) The chat page reports its own moves within a direct conversation as `moveChat`, which keeps
 *   the object panel. A group's other conversation is another panel subject, so it goes through `navigate`.
 */
import {
  ChatNewView,
  ChatView,
  ConnectedCollaborationGuide,
  ConnectedRecents,
  GroupNewView,
  GroupPanel,
  MemberPanelGuard,
  MembershipGuard,
  MobeCard,
  PersonPanel,
  createConversationPorts,
  useChatController,
  useChatNewController,
  useGroupNewController,
  useGroupPanel,
  usePeerApplication,
  usePersonPanel,
  type ConversationPorts,
} from '../../features/chat';
import { MessageLookup, SearchView, useSearchController } from '../../features/chat-search';
import { resolveViewedOrgId, useJoinOrCreate, useOrgDomain } from '../../features/org';
import { useCallback, useRef } from 'react';
import { localUserAddress } from '../../lib/user-address';
import { unavailableNotice } from '../../components/notifications';
import type { ChatRoute, GuiRoute } from '../../state/routes';
import { usePageAvailable } from '../page-availability';
import { defineRouteModule, type AvailabilityContext, type RouteContext } from './types';

type ChatPorts = ConversationPorts;
type Ctx = RouteContext<ChatPorts>;

function useConversationNavigation({ shell: { navigate, notify, currentOrgId }, canCall }: Ctx) {
  const { snapshot } = useOrgDomain();
  const orgId = currentOrgId ?? resolveViewedOrgId(null, snapshot);
  return useCallback((next: GuiRoute) => {
    if (next.page === 'feed' && (!canCall('feed.blocks.list') || (next.shareLink && !canCall('feed.blocks.ref.resolve')))) {
      notify(unavailableNotice('动态'));
      return;
    }
    if (orgId && next.page === 'chat' && next.conversationId?.startsWith('g.') && next.orgId === undefined) {
      navigate({ ...next, orgId });
    } else navigate(next);
  }, [canCall, navigate, notify, orgId]);
}

function ChatRoutePage({ ctx, route }: { readonly ctx: Ctx; readonly route: ChatRoute }) {
  const open = useConversationNavigation(ctx);
  const { moveChat } = ctx.shell;
  const inGroup = useRef(false);
  const navigate = useCallback((next: GuiRoute) => {
    if (next.page === 'chat' && (next.conversationId || next.draftId) && !inGroup.current) moveChat(next);
    else open(next);
  }, [moveChat, open]);
  const { snapshot } = useOrgDomain();
  const owner = localUserAddress(ctx.state.sessionIdentity);
  const chat = useChatController({
    draftOrg: owner && owner === ctx.capabilities.chatDrafts?.store.localOwner && snapshot.status === 'ready' && snapshot.orgs
      ? JSON.stringify([resolveViewedOrgId(ctx.shell.currentOrgId, snapshot)]) : null,
    capabilities: ctx.capabilities,
    route,
    navigate,
    openPanel: ctx.shell.openPanel,
    avatar: ctx.ports?.avatar,
    recap: ctx.ports?.recap,
    readPorts: ctx.ports,
    findConversation: ctx.ports?.find,
    toast: ctx.shell.toast,
  });
  inGroup.current = chat.model.subject?.kind === 'group';
  const application = usePeerApplication({ capabilities: ctx.capabilities, currentOrgId: ctx.shell.currentOrgId,
    subject: chat.model.subject, people: ctx.ports?.people });
  const memory = ctx.shell.lookupMemory;
  const destination = memory?.destination;
  const back = ctx.authenticated && destination && destination.id === route.conversationId
    && destination.messageId === route.focusMessageId ? (
      <MessageLookup returning key={JSON.stringify([ctx.shell.currentOrgId, ctx.capabilities.chatSession?.actor,
        ctx.capabilities.chatSession?.generation, destination.groupId, destination.id, destination.messageId])}
        read={ctx.capabilities.messageRead} groups={ctx.capabilities.groupChatRead} groupId={destination.groupId}
        memory={memory} watch={ctx.capabilities.watchGroupList}
        onOpen={(conversationId, focusMessageId) => ctx.shell.navigate({ page: 'chat', conversationId, focusMessageId })} />
    ) : null;
  return <ChatView {...chat} application={application} focusRequest={route} returnSearch={back} />;
}

function ChatNewRoute({ ctx }: { readonly ctx: Ctx }) {
  const view = useChatNewController({ currentOrgId: ctx.shell.currentOrgId, capabilities: ctx.capabilities, navigate: ctx.shell.navigate,
    backToChat: ctx.shell.backToChat, avatar: ctx.ports?.avatar, people: ctx.ports?.people });
  return <ChatNewView {...view} />;
}

function GroupNewRoute({ ctx }: { readonly ctx: Ctx }) {
  const onCreateOrg = useJoinOrCreate(ctx.shell);
  const view = useGroupNewController({ currentOrgId: ctx.shell.currentOrgId, capabilities: ctx.capabilities, navigate: ctx.shell.navigate, onCreateOrg,
    backToChat: ctx.shell.backToChat, notify: ctx.shell.notify, avatar: ctx.ports?.avatar, people: ctx.ports?.people });
  return <GroupNewView {...view} />;
}

function SearchRoute({ ctx }: { readonly ctx: Ctx }) {
  const view = useSearchController({ capabilities: ctx.capabilities, ports: ctx.ports,
    navigate: useConversationNavigation(ctx), closePopover: ctx.shell.closePopover });
  return <SearchView {...view} />;
}

function Recents({ ctx }: { readonly ctx: Ctx }) {
  const { shell, capabilities, ports, canCall, authenticated, state } = ctx;
  const open = useConversationNavigation(ctx);
  const newShown = usePageAvailable('chat-new');
  const orgShown = usePageAvailable('org');
  const groupNewShown = usePageAvailable('group-new');
  const selectedId = shell.route.page === 'chat' ? shell.route.conversationId ?? null : null;
  return (
    <div className="collab-guide-stack">
      <div className="collab-guide-stack__recents">
        <ConnectedRecents
          capabilities={capabilities}
          ports={ports}
          selectedId={selectedId}
          onOpen={conversationId => open({ page: 'chat', conversationId })}
          onNew={newShown ? () => shell.navigate({ page: 'chat-new' }) : undefined}
        />
      </div>
      <ConnectedCollaborationGuide
        shell={shell}
        capabilities={capabilities}
        canCall={canCall}
        authenticated={authenticated}
        selectedId={selectedId}
        sessionIdentity={state.sessionIdentity ?? null}
        access={{ org: orgShown, groupNew: groupNewShown }}
      />
    </div>
  );
}

function GroupPanelRoute({ ctx, conversationId, startAdding }: { ctx: Ctx; conversationId: string; startAdding?: boolean }) {
  const avatarShown = usePageAvailable('avatar');
  const view = useGroupPanel({ conversationId, startAdding, currentOrgId: ctx.shell.currentOrgId, capabilities: ctx.capabilities, ports: ctx.ports, canCall: ctx.canCall,
    canChangeAvatar: avatarShown, navigate: ctx.shell.navigate, openPanel: ctx.shell.openPanel, notify: ctx.shell.notify });
  return <GroupPanel {...view} search={<MessageLookup key={JSON.stringify([ctx.shell.currentOrgId, conversationId, ctx.capabilities.chatSession?.generation])}
    groupId={conversationId} groups={ctx.capabilities.groupChatRead} watch={ctx.capabilities.watchGroupList}
    memory={ctx.shell.lookupMemory} onOpen={(id, focusMessageId) => {
      ctx.shell.openPanel(null);
      ctx.shell.navigate({ page: 'chat', conversationId: id, focusMessageId });
    }} />} />;
}

function PersonPanelRoute({ ctx, userId }: { readonly ctx: Ctx; readonly userId: string }) {
  const view = usePersonPanel({ userId, capabilities: ctx.capabilities, ports: ctx.ports, openPanel: ctx.shell.openPanel });
  const chat = usePageAvailable('chat');
  return <PersonPanel {...view} chatShell={chat && ctx.capabilities.chatSession && ctx.capabilities.chatSend ? ctx.shell : undefined} />;
}

function useChatEntryAvailable({ capabilities }: AvailabilityContext<ConversationPorts>): boolean {
  return capabilities.chatTargets !== undefined || capabilities.messageRead !== undefined;
}

export const conversationsModule = defineRouteModule<ChatPorts>({
  id: 'conversations',
  createPorts: (input) => createConversationPorts(input),
  pages: {
    chat: (ctx) => <MembershipGuard capabilities={ctx.capabilities} id={ctx.route.conversationId ?? ''}
      onBack={() => ctx.shell.navigate({ page: 'chat' })}>
      <ChatRoutePage ctx={ctx} route={ctx.route} />
    </MembershipGuard>,
    'chat-new': (ctx) => <ChatNewRoute ctx={ctx} />,
    'group-new': (ctx) => <GroupNewRoute ctx={ctx} />,
  },

  available: {
    chat: useChatEntryAvailable,
    'chat-new': ({ capabilities }) => Boolean(capabilities.chatTargets && capabilities.messageRead && capabilities.chatSend && capabilities.chatSession?.actor),
    'group-new': ({ capabilities, canCall }) => Boolean(capabilities.groupAdmin) && canCall('conversations.create'),
  },

  popovers: {
    search: { render: (ctx) => <SearchRoute ctx={ctx} />, gatedBy: 'chat' },
  },

  panels: {
    group: (ctx) => ctx.subject.kind === 'group'
      ? <MemberPanelGuard capabilities={ctx.capabilities} id={ctx.subject.conversationId} onClose={() => ctx.shell.openPanel(null)}>
          <GroupPanelRoute key={`${ctx.subject.conversationId}:${!!ctx.subject.addMembers}`} ctx={ctx}
            conversationId={ctx.subject.conversationId} startAdding={ctx.subject.addMembers} />
        </MemberPanelGuard> : null,
    person: (ctx) => ctx.subject.kind === 'person'
      ? <PersonPanelRoute key={ctx.subject.userId} ctx={ctx} userId={ctx.subject.userId} /> : null,
  },

  sidebar: {
    mobeCard: (ctx) => <MobeCard navigate={ctx.shell.navigate} ports={ctx.ports} route={ctx.shell.route} />,
    recents: (ctx) => <Recents ctx={ctx} />,
  },
});
