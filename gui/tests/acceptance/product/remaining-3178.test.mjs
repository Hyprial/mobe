// @vitest-environment node
import { describe } from 'vitest';
import { checkJourneys } from './support/registration.mjs';

describe('#3178 product coverage', () => {
  checkJourneys({
    'F10.01': ['agent-chats', 'aggregate'],
    'F10.03': ['agent-choice', 'target'],
    'F10.04': ['agent-chats', 'drafts'],
    'G11': ['group-exchange', 'authors'],
    'G14': ['group-topics', 'drafts'],
    'G15': ['feed-return', 'highlight'],
    'F12.02': ['send-recovery', 'before-write'],
    'F12.04': ['selected-mention', 'literal'],
    'F13.01': ['search-conversations', 'empty'],
    'F14.01': ['new-group-topic', 'cancel'],
    'F14.02': ['group-topics', 'late'],
    'F28.01': ['history-pages', 'paging'],
    'F28.03': ['send-recovery', 'receipt', 'device-and-read', 'offline-recheck'],
    'F29.01': ['stream-restore', 'lookup', 'detail-recheck', 'detail-revoke'],
  });
});
