/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §2.7, F-interfaces §9):
 * - The route names the conversation; the controllers follow it. `chat.conversationId` is the document id of a
 *   direct conversation (`c.…`) or a group id (`g.…`). The legacy send id of a session is accepted too, and so is a
 *   target URI: `open-agent-chat` and `open-chat` name their target as `targetUri` (2026-12-09), but the fixture
 *   path's `select-target` and the unused `open-chat-draft` still write a target id into `conversationId` until
 *   they are removed with the old chat paths.
 * - A route that names nothing the directory lists yet stays unresolved and is tried again when the directory
 *   changes; nothing is selected on a guess.
 * - The route a selection produces prefers the conversation's document id, then the target URI, so a target
 *   without a conversation is `targetUri` and moves to its document id once the first send creates one.
 */
import type { ChatRoute } from '../../../../state/routes';
import type { ConversationHead } from '../../../chat-channels';

export type ChatSelection =
  | { readonly kind: 'none' }
  | { readonly kind: 'group'; readonly groupId: string }
  | { readonly kind: 'session'; readonly peer: string; readonly legacyId: string }
  | { readonly kind: 'target'; readonly targetId: string }
  | { readonly kind: 'unresolved' };

export interface ChatDirectory {
  readonly targetIds: readonly string[];
  readonly sessions: readonly ConversationHead[];
  readonly groupIds: readonly string[];
}

export type ChatRouteRef = Pick<ChatRoute, 'conversationId' | 'targetUri' | 'draftId' | 'orgId'>;

export function chatRouteKey(route: ChatRouteRef): string {
  return JSON.stringify([route.conversationId, route.targetUri, route.draftId, route.orgId]);
}

export function selectionForRoute(route: ChatRouteRef, directory: ChatDirectory): ChatSelection {
  const id = route.conversationId;
  if (id) {
    if (directory.groupIds.includes(id)) return { kind: 'group', groupId: id };
    const session = directory.sessions.find(head => head.documentId === id || head.conversationId === id);
    if (session) return { kind: 'session', peer: session.peer, legacyId: session.conversationId };
    if (directory.targetIds.includes(id)) return { kind: 'target', targetId: id };
    return { kind: 'unresolved' };
  }
  if (route.targetUri) {
    return directory.targetIds.includes(route.targetUri)
      ? { kind: 'target', targetId: route.targetUri }
      : { kind: 'unresolved' };
  }
  return { kind: 'none' };
}

/** The route for a direct target: its conversation's document id when one is known, else the target URI. */
export function routeForTarget(
  targetId: string,
  entry: { readonly conversationId: string | null; readonly documentId?: string | null } | undefined,
  sessions: readonly ConversationHead[],
  orgId?: string,
): ChatRoute {
  const session = entry?.conversationId
    ? sessions.find(head => head.peer === targetId && head.conversationId === entry.conversationId)
    : undefined;
  const documentId = session?.documentId ?? entry?.documentId;
  const target = documentId ? { conversationId: documentId } : { targetUri: targetId };
  return { page: 'chat', ...target, ...(orgId === undefined ? {} : { orgId }) };
}
