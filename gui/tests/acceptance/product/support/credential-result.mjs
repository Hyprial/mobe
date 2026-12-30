import assert from 'node:assert/strict';
import { Unavailable } from './runtime.mjs';

export function verifyConnection(status) {
  if (status.includes('尚未核实此账号')) {
    assert.doesNotMatch(status, /连接成功/, 'conflicting account evidence');
    assert.match(status, /账号已启用/);
    throw new Unavailable();
  }
  assert.match(status, /连接成功/);
  assert.match(status, /e2e-model/);
}
