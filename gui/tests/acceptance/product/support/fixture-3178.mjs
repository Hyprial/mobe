import { fixtureFor } from './runtime.mjs';

export const { fixture } = fixtureFor('3178', [
  'message.send', 'conversations.post', 'conversations.history', 'conversations.list',
  'orgfs.members', 'conversations.members.add', 'conversations.group.create',
]);
