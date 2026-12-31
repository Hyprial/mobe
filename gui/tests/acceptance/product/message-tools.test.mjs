// @vitest-environment node
import { describe } from 'vitest';
import { checkJourneys } from './support/registration.mjs';

describe('message-tools', () => checkJourneys({
  'F12.09': ['message-tools', 'no-send'],
  'F13.02': ['message-tools', 'no-send'],
  'F28.05': ['message-tools', 'no-send'],
}));
