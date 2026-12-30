// @vitest-environment node
import { describe } from 'vitest';
import { checkJourneys } from './support/registration.mjs';

describe('credential-check', () => checkJourneys({
  'F16.04': ['credential-check', 'read-only'],
}));
