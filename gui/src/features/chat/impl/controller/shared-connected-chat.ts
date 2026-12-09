/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §2.7):
 * - The recent list in the sidebar and the chat page read one ConnectedChatController per connection. The shell
 *   renders the two as separate slots, so the controller is kept per capabilities object (the composition builds
 *   that object once per connection) instead of inside either component; neither reads the daemon a second time.
 * - Polling runs while at least one of them is mounted and stops with the last one. A remount on the same
 *   connection keeps the controller's state (selection, drafts, recovery key) instead of starting from nothing.
 * - Refusals go to the reporter of whichever user rendered last; every user hands in the same notifier.
 * - No chat directory without `messageRead`: the hook then returns null and nothing is faked. A connection that reads
 *   but has no chat-object directory (`chatTargets`) lists and reads participant-scoped direct conversations with
 *   the send port left unbound, which replaces the deleted read-only reader
 *   (P1 layer G, 2026-12-09; P1-plan §2.5).
 * - The inbox/outbox query port is handed to the controller only while the served catalog admits `message.query`
 *   (#569 mobile guard, 2026-12-09). The mobile whitelist does not, so the phone reader issues only
 *   conversations.list and conversations.history instead of asking a method its connection refuses.
 */
import { useEffect } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { accessRefusal } from '../../../../client';
import { ConnectedChatController, pollHistory, type ConnectedChatPort } from '../../../chat-channels';

type Reporter = NonNullable<ConnectedChatPort['reportUnavailable']>;

interface SharedEntry {
  readonly controller: ConnectedChatController;
  readonly reporter: { current: Reporter | undefined };
  readonly scope: { current?: ChatSessionScope };
  users: number;
  stop: (() => void) | null;
}

type ChatSessionScope = NonNullable<GuiCapabilities['chatSession']> & {
  send?: GuiCapabilities['chatSend'];
};

const SHARED = new WeakMap<GuiCapabilities, SharedEntry>();
let activeSession: ChatSessionScope | undefined;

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
    send: chatTargets ? capabilities.chatSend : undefined,
    identity: capabilities.chatSession?.actor,
    isCurrentSession: () => scope.current !== undefined && scope.current === activeSession,
    reportUnavailable: (subject, detail) => reporter.current?.(subject, detail),
  });
  const entry: SharedEntry = { controller, reporter, scope, users: 0, stop: null };
  SHARED.set(capabilities, entry);
  return entry;
}

/** The connection's one chat controller, started and polled while any user is mounted; null without the ports. */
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
      entry.stop = pollHistory(() => { void entry.controller.refresh(); });
    }
    return () => {
      entry.users -= 1;
      if (entry.users === 0) {
        entry.stop?.();
        entry.stop = null;
      }
    };
  }, [capabilities, entry]);
  return entry?.controller ?? null;
}
