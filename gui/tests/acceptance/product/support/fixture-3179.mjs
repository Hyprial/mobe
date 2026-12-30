import { fixtureFor } from './runtime.mjs';

export const { fixture, connect } = fixtureFor('3179', [
  'message.send', 'conversations.post', 'conversations.history', 'conversations.list',
  'agent.create', 'agent.start', 'agent.stop', 'agent.reset', 'agent.reset.preview', 'agent.list',
]);
