// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { checkJourneys } from './support/registration.mjs';

import { verifyConnection } from './support/credential-result.mjs';
import { Unavailable } from './support/runtime.mjs';

it('F16.04 不把网关可读或其他账号的模型登记为指定账号连接成功', () => {
  expect(() => verifyConnection('账号已启用。尚未核实此账号的连接和模型权限。')).toThrow(Unavailable);
  expect(() => verifyConnection('连接成功')).toThrow();
  expect(() => verifyConnection('连接成功 e2e-model')).toThrow(Unavailable);
  expect(() => verifyConnection('尚未核实此账号。连接成功 e2e-model')).toThrow(/conflicting/);
});

describe('credential-check', () => checkJourneys({
  'F16.04': ['credential-check', 'read-only'],
}));
