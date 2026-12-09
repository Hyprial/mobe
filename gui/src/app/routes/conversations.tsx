/**
 * Decision record (GUI rework F, 2026-12-08; owner slice P1):
 * - Pages chat, chat-new and group-new. F mounts the existing chat pages unchanged on `chat`, chosen from the
 *   composition exactly as the old shell did; chat-new and group-new are placeholders until P1 replaces them.
 * - A placeholder offers no entry (coordinator ruling, critic-486 m8, 2026-12-09): `chat-new` and `group-new`
 *   are `available: () => false` until P1 builds them, so the shell draws no ＋ item for a page that is only a
 *   title and a route to one lands on the first shown page. P1 removes the two lines with the placeholders.
 * - The live-mode line that used to sit above the old chat now belongs to the old live chat page.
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
 *   (avatars through the shared loader). Other compositions (fixture, live, contract runtime, read-only reader)
 *   keep the old pages until layer G deletes them. Until layers B, E and F land, the connected chat has no mention
 *   picker, group creation or member panel.
 * - (P1 layer C) Until the viewed-organisation selector is exported, recap publishing uses the same shell
 *   organisation choice as the feed page; without an explicit choice the daemon selects the destination.
 */
import { PlaceholderPage } from '../../components/shell';
import { MessageSessionsSection } from '../../features/chat-channels';
import { accessRefusal } from '../../client';
import { ChatPage } from '../../pages/ChatPage';
import { ConnectedChatPage } from '../../pages/ConnectedChatPage';
import { LiveChatPage } from '../../pages/live';
import {
  ChatView,
  ConnectedRecents,
  MobeCard,
  createConversationPorts,
  useChatController,
  type ConversationPorts,
} from '../../features/chat';
import { SearchView, useSearchController } from '../../features/chat-search';
import { orgDisplayName, useOrgDomain } from '../../features/org';
import type { ChatRoute } from '../../state/routes';
import { usePageAvailable } from '../page-availability';
import { defineRouteModule, type AvailabilityContext, type RouteContext } from './types';

type Ctx = RouteContext<ConversationPorts>;

function ChatRoutePage({ ctx, route }: { readonly ctx: Ctx; readonly route: ChatRoute }) {
  const { capabilities, composition } = ctx;
  if (composition.chat.connected && capabilities.chatTargets && capabilities.messageRead) {
    return <ConnectedChat ctx={ctx} route={route} />;
  }
  return <LegacyChat ctx={ctx} route={route} />;
}

function ConnectedChat({ ctx, route }: { readonly ctx: Ctx; readonly route: ChatRoute }) {
  const { snapshot } = useOrgDomain();
  const org = ctx.shell.currentOrgId;
  const destination = snapshot.status === 'ready'
    ? snapshot.orgs?.find(row => row.id === (org ?? snapshot.currentOrgId)) : undefined;
  const chat = useChatController({
    capabilities: ctx.capabilities,
    route,
    navigate: ctx.shell.navigate,
    openPanel: ctx.shell.openPanel,
    avatar: ctx.ports?.avatar,
    recap: ctx.ports?.recap,
    readPorts: ctx.ports,
    shareTarget: { org, name: destination ? orgDisplayName(destination) : '当前组织' },
    toast: ctx.shell.toast,
  });
  return <ChatView {...chat} />;
}

function LegacyChat({ ctx, route }: { readonly ctx: Ctx; readonly route: ChatRoute }) {
  const { capabilities, state, dispatch, composition } = ctx;
  const { connected, live, chatContract } = composition.chat;
  const contactsShown = usePageAvailable('contacts');
  const manageTarget = contactsShown ? (agentId: string) => dispatch({ type: 'open-agent', agentId }) : undefined;
  const methodAccess = capabilities.methodAccess;
  const readOnlyChat = connected && !capabilities.chatTargets
    && accessRefusal(methodAccess, 'conversations.list') === null
    && accessRefusal(methodAccess, 'conversations.history') === null
    ? capabilities.messageRead : undefined;
  if (readOnlyChat) {
    return <section className="page page-chat" data-page="chat"><MessageSessionsSection api={readOnlyChat} /></section>;
  }
  if (connected) {
    return (
      <ConnectedChatPage
        initialTargetId={state.chatIntentTargetId}
        openedTargetIds={state.openedChatTargetIds}
        onIntentConsumed={() => dispatch({ type: 'clear-chat-intent' })}
        route={route}
        onNavigate={ctx.shell.navigate}
      />
    );
  }
  const runtime = chatContract ?? live;
  if (runtime) {
    return (
      <>
        {live && !chatContract ? (
          <p className="live-mode-notice" role="note">
            {live.status === 'ready' ? '聊天和飞书已连接。' : live.status === 'error' ? '聊天和飞书未连接。' : '正在连接聊天和飞书…'}
          </p>
        ) : null}
        <LiveChatPage live={runtime} onManageTarget={manageTarget} />
      </>
    );
  }
  return <ChatPage state={state} dispatch={dispatch} />;
}

function SearchRoute({ ctx }: { readonly ctx: Ctx }) {
  const view = useSearchController({ capabilities: ctx.capabilities, ports: ctx.ports,
    navigate: ctx.shell.navigate, closePopover: ctx.shell.closePopover });
  return <SearchView {...view} />;
}

function Recents({ ctx }: { readonly ctx: Ctx }) {
  const { shell, capabilities, composition, ports } = ctx;
  const newShown = usePageAvailable('chat-new');
  if (!composition.chat.connected) return null;
  const selectedId = shell.route.page === 'chat' ? shell.route.conversationId ?? null : null;
  return (
    <ConnectedRecents
      capabilities={capabilities}
      ports={ports}
      selectedId={selectedId}
      onOpen={conversationId => shell.navigate({ page: 'chat', conversationId })}
      onNew={newShown ? () => shell.navigate({ page: 'chat-new' }) : undefined}
    />
  );
}

function useChatEntryAvailable({ capabilities, composition }: AvailabilityContext<ConversationPorts>): boolean {
  return composition.chat.connected
    ? capabilities.chatTargets !== undefined || capabilities.messageRead !== undefined
    : composition.chat.live !== null || composition.chat.chatContract !== null;
}

export const conversationsModule = defineRouteModule<ConversationPorts>({
  id: 'conversations',
  createPorts: (input) => createConversationPorts(input),
  pages: {
    chat: (ctx) => <ChatRoutePage ctx={ctx} route={ctx.route} />,
    'chat-new': () => <PlaceholderPage title="新对话" />,
    'group-new': () => <PlaceholderPage title="新建群聊" />,
  },

  available: {
    chat: useChatEntryAvailable,
    'chat-new': () => false,
    'group-new': () => false,
  },

  popovers: {
    search: { render: (ctx) => <SearchRoute ctx={ctx} />, gatedBy: 'chat' },
  },

  sidebar: {
    mobeCard: () => <MobeCard />,
    recents: (ctx) => <Recents ctx={ctx} />,
  },
});
