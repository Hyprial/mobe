import { useEffect, useMemo } from 'react';
import type { GuiCapabilities } from '../../../app/capabilities';
import { ConnectedChatController, type ConnectedChatPort } from './connected-chat';
import { pollHistory } from './history-progress';

export function useConnectedChat(
  capabilities: GuiCapabilities,
  ports: { readonly chatTargets: NonNullable<GuiCapabilities['chatTargets']>; readonly messageRead: NonNullable<GuiCapabilities['messageRead']> },
  reportUnavailable?: ConnectedChatPort['reportUnavailable'],
): ConnectedChatController {
  const { chatTargets, messageRead } = ports;
  const controller = useMemo(() => new ConnectedChatController({
    targets: chatTargets,
    query: view => messageRead.query(view),
    conversations: (cursor, kinds) => messageRead.conversations(cursor, kinds),
    includeGroups: capabilities.groupChatRead !== undefined,
    history: (documentId, cursor, mode) => messageRead.history(documentId, cursor, mode),
    send: capabilities.chatSend,
    identity: capabilities.chatSession?.actor,
    reportUnavailable,
  }), [chatTargets, messageRead, capabilities.groupChatRead, capabilities.chatSend,
    capabilities.chatSession?.actor, reportUnavailable]);
  useEffect(() => {
    void controller.start();
    return pollHistory(() => { void controller.refresh(); });
  }, [controller]);
  return controller;
}
