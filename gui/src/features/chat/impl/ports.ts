/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §2.1, F §8.3, P2 avatar surface):
 * - The conversations module's own ports, built once per connection by `createPorts` from the client and the
 *   method access the capabilities use. The chat, send and group ports stay on the capabilities; only methods new
 *   to the rework come through here.
 * - Avatars go through the shared loader (`createAvatarPorts`); this slice only reads them.
 * - Recap, publish, unread, title and find ports join as their layers land; a field is undefined when the session
 *   catalog does not serve the method.
 */
import { accessRefusal } from '../../../client';
import type {
  ConversationsRecapRequestParams, ConversationsRecapRequestResult,
  ConversationsRecapStatusParams, ConversationsRecapStatusResult,
  ConversationsRecapTagsAddParams, ConversationsRecapTagsAddResult,
  ConversationsRecapsListParams, ConversationsRecapsListResult,
  ConversationsReadMarkResult, ConversationsUnreadListResult,
  ConversationsTitleSetParams, ConversationsTitleSetResult, IdentityUsersListResult,
} from '../../../client/generated/types';
import { createAvatarPorts, type AvatarPortInput, type AvatarPorts } from '../../avatar';
import { createFeedApiFromClient, type FeedApi } from '../../feed';

export interface RecapPorts {
  readonly list?: (params: ConversationsRecapsListParams) => Promise<ConversationsRecapsListResult>;
  readonly status?: (params: ConversationsRecapStatusParams) => Promise<ConversationsRecapStatusResult>;
  readonly request?: (params: ConversationsRecapRequestParams) => Promise<ConversationsRecapRequestResult>;
  readonly addTags?: (params: ConversationsRecapTagsAddParams) => Promise<ConversationsRecapTagsAddResult>;
  readonly publish?: FeedApi['publish'];
}

export type ConversationUnreadItem = ConversationsUnreadListResult['items'][number];
export type ConversationUnreadPreview = NonNullable<ConversationUnreadItem['preview']>;
export type ConversationReadMarkResult = ConversationsReadMarkResult;
export type ConversationPerson = IdentityUsersListResult['users'][number];

export interface ConversationPorts {
  readonly avatar: AvatarPorts;
  readonly recap: RecapPorts;
  readonly unread?: (conversationIds?: readonly string[]) => Promise<readonly ConversationUnreadItem[]>;
  readonly markRead?: (conversationId: string, throughMessageId: string) => Promise<ConversationReadMarkResult>;
  readonly find?: (target: string) => Promise<string | null>;
  readonly people?: () => Promise<readonly ConversationPerson[]>;
  readonly setTitle?: (params: ConversationsTitleSetParams) => Promise<ConversationsTitleSetResult>;
}

export function createConversationPorts(input: AvatarPortInput): ConversationPorts {
  const { client, methodAccess } = input;
  const served = (method: string) => accessRefusal(methodAccess, method) === null;
  const conversations = client.conversations;
  const unread = served('conversations.unread.list') && conversations?.unread?.list
    ? async function listUnread(ids?: readonly string[]) {
      return (await conversations.unread.list(ids ? { conversationIds: [...ids] } : {})).items;
    }
    : undefined;
  const markRead = served('conversations.read.mark') && conversations?.read?.mark
    ? function markConversationRead(conversationId: string, throughMessageId: string) {
      return conversations.read.mark({ conversationId, throughMessageId });
    }
    : undefined;
  const find = served('conversations.find') && conversations?.find
    ? async function findConversation(target: string) {
      return (await conversations.find({ target })).conversationId;
    }
    : undefined;
  const users = client.identity?.users;
  const people = served('identity.users.list') && users?.list
    ? async () => (await users.list({})).users
    : undefined;
  return {
    avatar: createAvatarPorts(input),
    ...(unread ? { unread } : {}),
    ...(markRead ? { markRead } : {}),
    ...(find ? { find } : {}),
    ...(people ? { people } : {}),
    setTitle: served('conversations.title.set') ? conversations?.title?.set : undefined,
    recap: {
      list: served('conversations.recaps.list') ? client.conversations?.recaps?.list : undefined,
      status: served('conversations.recap.status') ? client.conversations?.recap?.status : undefined,
      request: served('conversations.recap.request') ? client.conversations?.recap?.request : undefined,
      addTags: served('conversations.recap.tags.add') ? client.conversations?.recap?.tags?.add : undefined,
      publish: served('feed.publish') && typeof client.feed?.publish === 'function'
        ? createFeedApiFromClient(client, { access: methodAccess }).publish : undefined,
    },
  };
}
