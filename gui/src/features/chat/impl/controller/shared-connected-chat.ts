/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §2.7):
 * - The recent list in the sidebar and the chat page read one ConnectedChatController per connection. The shell
 *   renders the two as separate slots, so the controller is kept per capabilities object (the composition builds
 *   that object once per connection) instead of inside either component; neither reads the daemon a second time.
 * - Polling runs while at least one of them is mounted and stops with the last one. A remount on the same
 *   connection keeps the controller's state (selection, drafts, recovery key) instead of starting from nothing.
 * - Refusals go to the reporter of whichever user rendered last; every user hands in the same notifier.
 * - No chat directory without `messageRead`: the hook then returns null and nothing is faked. A connection that reads
 *   but has no chat-object directory (`chatTargets`) gets the controller with an empty target list: it lists and reads
 *   the conversations the daemon serves and offers no composer, which replaces the deleted read-only reader
 *   (P1 layer G, 2026-12-09; P1-plan §2.5).
 */
import { useEffect } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { ConnectedChatController, pollHistory, type ConnectedChatPort } from '../../../chat-channels';

type Reporter = NonNullable<ConnectedChatPort['reportUnavailable']>;

interface SharedEntry {
  readonly controller: ConnectedChatController;
  readonly reporter: { current: Reporter | undefined };
  users: number;
  stop: (() => void) | null;
}

const SHARED = new WeakMap<GuiCapabilities, SharedEntry>();
const NO_TARGETS: ConnectedChatPort['targets'] = async () => [];

function entryFor(capabilities: GuiCapabilities): SharedEntry | null {
  const { chatTargets, messageRead } = capabilities;
  if (!messageRead) return null;
  const known = SHARED.get(capabilities);
  if (known) return known;
  const reporter: SharedEntry['reporter'] = { current: undefined };
  const controller = new ConnectedChatController({
    targets: chatTargets ?? NO_TARGETS,
    query: view => messageRead.query(view),
    conversations: (cursor, kinds) => messageRead.conversations(cursor, kinds),
    includeGroups: capabilities.groupChatRead !== undefined,
    history: (documentId, cursor, mode) => messageRead.history(documentId, cursor, mode),
    send: capabilities.chatSend,
    identity: capabilities.chatSession?.actor,
    reportUnavailable: (subject, detail) => reporter.current?.(subject, detail),
  });
  const entry: SharedEntry = { controller, reporter, users: 0, stop: null };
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
    if (!entry) return undefined;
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
  }, [entry]);
  return entry?.controller ?? null;
}
