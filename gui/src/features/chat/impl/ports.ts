/**
 * Decision record (GUI rework P1, 2026-12-09; conversation recap blocks #746, 2026-12-13):
 * - The conversations module's own ports, built once per connection by `createPorts` from the client and the
 *   method access the capabilities use. The chat, send and group ports stay on the capabilities.
 * - Avatars go through the shared loader (`createAvatarPorts`); this slice only reads them.
 * - Recap blocks come inline from `conversations.history`; editing uses `conversations.block.edit` and
 *   publishing/unpublishing uses `feed.blocks.publish`.
 */
import { accessRefusal } from '../../../client';
import type {
  ConversationsReadMarkResult,
  ConversationsTitleSetParams,
  ConversationsTitleSetResult,
  ConversationsUnreadListResult,
  IdentityUsersListResult,
} from '../../../client/generated/types';
import { createAvatarPorts, type AvatarPortInput, type AvatarPorts } from '../../avatar';
import { createFeedBlocksApiFromClient } from '../../feed';
import type {
  RecapBlockEditInput,
  RecapBlockEditResult,
  RecapPublishOutcome,
  RecapPublishParams,
} from './message/recap-model';

export interface RecapPorts {
  readonly editBlock?: (params: RecapBlockEditInput) => Promise<RecapBlockEditResult>;
  readonly setPublished?: (params: RecapPublishParams) => Promise<RecapPublishOutcome>;
}

export type ConversationUnreadItem = ConversationsUnreadListResult['items'][number];
export type ConversationUnreadPreview = NonNullable<ConversationUnreadItem['preview']>;
export type ConversationReadMarkResult = ConversationsReadMarkResult;
export type ConversationPerson = IdentityUsersListResult['users'][number];

export interface ConversationPorts {
  readonly groupReadStateOnly?: boolean;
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
  const groupReadStateOnly = typeof conversations?.group?.list === 'function' && served('conversations.group.list');
  const unread = served('conversations.unread.list') && conversations?.unread?.list
    ? async function listUnread(ids?: readonly string[]) {
      const selected = groupReadStateOnly ? ids?.filter(id => id.startsWith('g.')) : ids;
      if (selected && !selected.length) return [];
      return (await conversations.unread.list(selected ? { conversationIds: [...selected] } : {})).items;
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
  const blockEdit = conversations?.block?.edit
    ? (params: RecapBlockEditInput) => conversations.block.edit({
      conversationId: params.conversationId,
      blockId: params.blockId,
      ...(params.message === undefined ? {} : { message: params.message }),
      ...(params.tags === undefined ? {} : { tags: [...params.tags] }),
      ...(params.expectedEditedAtMs === undefined ? {} : { expectedEditedAtMs: params.expectedEditedAtMs }),
    })
    : undefined;
  const feedApi = served('feed.blocks.publish') && typeof client.feed?.blocks?.publish === 'function'
    ? createFeedBlocksApiFromClient(client, { access: methodAccess })
    : undefined;
  return {
    groupReadStateOnly,
    avatar: createAvatarPorts(input),
    ...(unread ? { unread } : {}),
    ...(markRead ? { markRead } : {}),
    ...(find ? { find } : {}),
    ...(people ? { people } : {}),
    setTitle: served('conversations.title.set') ? conversations?.title?.set : undefined,
    recap: {
      editBlock: served('conversations.block.edit') ? blockEdit : undefined,
      setPublished: feedApi?.setPublished,
    },
  };
}
