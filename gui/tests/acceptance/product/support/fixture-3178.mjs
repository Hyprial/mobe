import { fixtureFor } from './runtime.mjs';

export const { fixture } = fixtureFor('3178', [
  'message.send', 'message.send.key_lookup', 'conversations.post', 'conversations.history', 'conversations.list',
  'conversations.read.mark', 'orgfs.members', 'conversations.members.add', 'conversations.group.create',
  'conversations.group.list', 'conversations.unread.list',
]);
