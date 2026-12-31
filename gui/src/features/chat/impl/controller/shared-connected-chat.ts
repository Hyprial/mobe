/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §2.7):
 * - The recent list in the sidebar and the chat page read one ConnectedChatController per connection. The shell
 *   renders the two as separate slots, so the controller is kept per capabilities object (the composition builds
 *   that object once per connection) instead of inside either component; neither reads the daemon a second time.
 * - The chat route owns history subscriptions. The sidebar shares the directory, drafts and recovery key.
 * - Refusals go to the reporter of whichever user rendered last; every user hands in the same notifier.
 * - The daemon catalog gates each write. Without a target directory a listed Agent session or a
 *   freshly verified organization contact is required.
 * - The inbox/outbox query port is handed to the controller only while the served catalog admits `message.query`
 *   (#569 mobile guard, 2026-12-09). The mobile whitelist does not, so the phone discovers conversations through conversations.list.
 * - The shared controller follows the connection's group list notices once, however many users it has (#1892).
 */
import { useEffect } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { accessRefusal } from '../../../../client';
import { ConnectedChatController, GroupSendController, type ConnectedChatPort, type GroupSendPort } from '../../../chat-channels';

type Reporter = NonNullable<ConnectedChatPort['reportUnavailable']>;

interface SharedEntry {
  readonly controller: ConnectedChatController;
  readonly reporter: { current: Reporter | undefined };
  readonly scope: { current?: ChatSessionScope };
  users: number;
  unwatch?: () => void;
}

type ChatSessionScope = NonNullable<GuiCapabilities['chatSession']> & {
  send?: GuiCapabilities['chatSend'];
};

const SHARED = new WeakMap<GuiCapabilities, SharedEntry>();
let activeSession: ChatSessionScope | undefined;

interface GroupSender {
  readonly controller: GroupSendController;
  port: GroupSendPort;
}

const GROUP_SENDERS = new WeakMap<GuiCapabilities, GroupSender>();

export function currentGroupSender(capabilities: GuiCapabilities) {
  return GROUP_SENDERS.get(capabilities)?.controller;
}

export function groupSender(capabilities: GuiCapabilities, port: GroupSendPort | undefined): GroupSendController | null {
  if (!port) return null;
  const cached = GROUP_SENDERS.get(capabilities);
  if (cached) {
    cached.port = port;
    return cached.controller;
  }
  const entry: GroupSender = {
    port,
    controller: new GroupSendController({
      ...port,
      reportUnavailable: (subject, detail) => entry.port.reportUnavailable?.(subject, detail),
      resolveMemberName: (groupId, memberId) => entry.port.resolveMemberName?.(groupId, memberId) ?? memberId,
    }),
  };
  GROUP_SENDERS.set(capabilities, entry);
  return entry.controller;
}

function activateChatSession({ chatSession, chatSend }: GuiCapabilities): ChatSessionScope | undefined {
  if (activeSession?.actor !== chatSession?.actor || activeSession?.generation !== chatSession?.generation) {
    activeSession?.send?.clear('identity-change');
    activeSession = chatSession ? { ...chatSession, send: chatSend } : undefined;
  } else if (activeSession && chatSend) {
    activeSession.send = chatSend;
  }
  return activeSession;
}

function entryFor(capabilities: GuiCapabilities): SharedEntry | null {
  const { chatTargets, messageRead } = capabilities;
  if (!messageRead) return null;
  const known = SHARED.get(capabilities);
  if (known && (!known.scope.current || known.scope.current === activeSession)) return known;
  const reporter: SharedEntry['reporter'] = { current: undefined };
  const scope: SharedEntry['scope'] = {};
  const controller = new ConnectedChatController({
    targets: chatTargets,
    ...(accessRefusal(capabilities.methodAccess, 'message.query') === null
      ? { query: (view: 'inbox' | 'outbox') => messageRead.query(view) } : {}),
    conversations: (cursor, kinds) => messageRead.conversations(cursor, kinds),
    includeGroups: capabilities.groupChatRead !== undefined,
    history: (documentId, cursor, mode) => messageRead.history(documentId, cursor, mode),
    draftStore: capabilities.chatDrafts?.store,
    send: capabilities.chatSend,
    identity: capabilities.chatSession?.actor,
    loginGeneration: capabilities.chatSession?.generation,
    login: capabilities.chatLogin,
    isCurrentSession: () => scope.current === activeSession,
    reportUnavailable: (subject, detail) => reporter.current?.(subject, detail),
  });
  const entry: SharedEntry = { controller, reporter, scope, users: 0 };
  SHARED.set(capabilities, entry);
  return entry;
}

/** The connection's one chat controller, shared by the chat route and recents. */
export function useSharedConnectedChat(
  capabilities: GuiCapabilities,
  reportUnavailable?: Reporter,
): ConnectedChatController | null {
  const entry = entryFor(capabilities);
  if (entry && reportUnavailable) entry.reporter.current = reportUnavailable;
  useEffect(() => {
    const scope = activateChatSession(capabilities);
    if (!entry) return undefined;
    entry.scope.current = scope;
    entry.users += 1;
    if (entry.users === 1) {
      void entry.controller.start();
      entry.unwatch = capabilities.watchGroupList?.(entry.controller.directoryChanged);
    }
    return () => {
      entry.users -= 1;
      if (entry.users > 0) return;
      entry.unwatch?.();
      entry.controller.directoryUnwatched();
      entry.controller.close();
    };
  }, [capabilities, entry]);
  return entry?.controller ?? null;
}
