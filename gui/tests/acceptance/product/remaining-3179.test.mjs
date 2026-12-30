// @vitest-environment node
import { describe } from 'vitest';
import { checkJourneys } from './support/registration.mjs';

describe('#3179 product coverage', () => {
  checkJourneys({
    'F15.01': ['first-assistant', 'cancel'],
    'F15.02': ['assistant-answer', 'reverse'],
    'F16.01': ['access-list', 'failure'],
    'F16.02': ['access-login', 'cancel'],
    'F16.03': ['access-key', 'redaction'],
    'F16.06': ['access-remove', 'cancel'],
    'F16.07': ['missing-tool', 'cancel'],
    'F16.10': ['custom-upstream', 'invalid'],
    'F17.04': ['agent-model', 'cancel'],
    'F17.10': ['adapter-member', 'occupied'],
    'F17.11': ['cell-edges', 'duplicate'],
  });
});
