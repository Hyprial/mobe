// @vitest-environment node
/**
 * Decision record (GUI rework P4 layer A, 2026-12-09): the pure half of the Key page. Copy follows
 * provider-settings.md v4.1 §3–§4 with the wording the unavailable-copy gate allows; the same error code with two
 * causes is told apart by the action that was taken, never by the message text.
 */
import { describe, expect, it } from 'vitest';
import {
  failureCopy,
  gatewayFromFailure,
  removalImpact,
  toProviderRows,
  validCallbackUrl,
  validProviderName,
} from '../../../src/features/model';
import { safeVerificationUrl } from '../../../src/features/model/impl/provider-keys-view-model';

const entry = (provider: string, accounts: [string, boolean][], keys: [string, boolean][]) => ({
  provider,
  enabled: true,
  accounts: accounts.map(([accountId, enabled]) => ({ accountId, enabled })),
  keys: keys.map(([keyId, enabled]) => ({ keyId, enabled })),
});

describe('provider rows', () => {
  it('sorts by provider id, counts accounts and keys, lists accounts before keys and marks the expanded one', () => {
    const rows = toProviderRows(
      [entry('openai', [], [['k1', true]]), entry('anthropic', [['a1', true]], [['k2', false], ['k3', true]])],
      new Set(['anthropic']),
    );
    expect(rows.map((row) => row.provider)).toEqual(['anthropic', 'openai']);
    expect(rows[0]).toMatchObject({ initial: 'A', summary: '账号登录 1 · Key 2', expanded: true });
    expect(rows[0].credentials).toEqual([
      { kind: 'account', id: 'a1', enabled: true },
      { kind: 'key', id: 'k2', enabled: false },
      { kind: 'key', id: 'k3', enabled: true },
    ]);
    expect(rows[1]).toMatchObject({ summary: '账号登录 0 · Key 1', expanded: false });
  });
});

describe('gateway state from a failed list read', () => {
  it('keeps a read failure apart from an empty list', () => {
    expect(gatewayFromFailure('SERVICE_UNAVAILABLE')).toBe('service-error');
    expect(gatewayFromFailure('CALLER_NOT_AUTHORIZED')).toBe('forbidden');
    expect(gatewayFromFailure('LOCAL_OPERATOR_REQUIRED')).toBe('forbidden');
    expect(gatewayFromFailure('DAEMON_ERROR')).toBe('read-failed');
    expect(gatewayFromFailure('NETWORK_ERROR')).toBe('read-failed');
  });
});

describe('removal impact', () => {
  it('names the remaining enabled credentials', () => {
    expect(removalImpact(entry('openai', [['a1', true]], [['k1', true], ['k2', true]]), { kind: 'key', id: 'k1' }))
      .toBe('使用 openai 的 Agent 会改用其余 2 个已启用的账号或 Key。');
  });

  it('warns that the gateway refuses to remove the last key in use when the others are disabled', () => {
    expect(removalImpact(entry('openai', [], [['k1', true], ['k2', false]]), { kind: 'key', id: 'k1' }))
      .toBe('网关会拒绝删除正在使用的最后一把 Key，请先启用另一把。');
  });

  it('says the models stop working when it is the only credential', () => {
    expect(removalImpact(entry('openai', [], [['k1', true]]), { kind: 'key', id: 'k1' }))
      .toBe('删除后 Agent 将不能调用它的模型。');
  });
});

describe('failure copy', () => {
  it('tells the two causes of MODEL_CONFIGURATION_CONFLICT apart by action', () => {
    const conflict = failureCopy({ code: 'MODEL_CONFIGURATION_CONFLICT', action: 'import-key', dispatch: 'dispatched' });
    expect(conflict).toEqual({
      kind: 'inline',
      text: '这个 provider 已存在，未重复新建。请刷新列表后，在已有 provider 下点击「再添加一把 Key」追加。',
    });
    expect(conflict.text).not.toContain('勾选');
    expect(failureCopy({ code: 'MODEL_CONFIGURATION_CONFLICT', action: 'remove', dispatch: 'dispatched' }))
      .toEqual({ kind: 'inline', text: '这是正在使用的最后一把 Key。请先启用另一把，再删除它。' });
  });

  it('tells the two causes of TARGET_NOT_FOUND apart by action', () => {
    expect(failureCopy({ code: 'TARGET_NOT_FOUND', action: 'import-key', dispatch: 'dispatched' }))
      .toEqual({ kind: 'inline', text: '本机网关不认识这个 provider 名。' });
    expect(failureCopy({ code: 'TARGET_NOT_FOUND', action: 'remove', dispatch: 'dispatched' }))
      .toEqual({ kind: 'refresh', text: '这个账号或 Key 已经不存在，列表已刷新。' });
  });

  it('treats an unknown outcome, SUBMIT_OUTCOME_UNKNOWN and a write DAEMON_ERROR as unknown', () => {
    const unknown = { kind: 'unknown', text: '这次操作没有成功，或没能确认。请先刷新列表核对；还不对，就在 Magpie 里修改，或更新 Magpie 后再试。' };
    expect(failureCopy({ code: 'SUBMIT_OUTCOME_UNKNOWN', action: 'import-key', dispatch: 'dispatched' })).toEqual(unknown);
    expect(failureCopy({ code: 'NETWORK_ERROR', action: 'remove', dispatch: 'unknown' })).toEqual(unknown);
    expect(failureCopy({ code: 'DAEMON_ERROR', action: 'import-key', dispatch: 'dispatched' })).toEqual(unknown);
  });

  it('says where to make a change that this Magpie has no way to take from mobe', () => {
    for (const action of ['set-enabled', 'update'] as const) {
      expect(failureCopy({ code: 'UNSUPPORTED_CAPABILITY', action, dispatch: 'dispatched' }))
        .toEqual({ kind: 'inline', text: '这个版本的 Magpie 做不了这项修改。请更新 Magpie，或在 Magpie 里修改。' });
    }
  });

  it('maps the remaining declared codes to the page copy', () => {
    expect(failureCopy({ code: 'MODEL_AUTH_UNAVAILABLE', action: 'begin-login', dispatch: 'dispatched' }).text)
      .toBe('请在模型网关里开启订阅账号发现后再登录。');
    expect(failureCopy({ code: 'INVALID_ARGUMENT', action: 'import-key', dispatch: 'dispatched' }).text)
      .toBe('请粘贴一把完整的 Key（不含空格或换行）。');
    expect(failureCopy({ code: 'MODEL_UPSTREAM_ERROR', action: 'import-key', dispatch: 'dispatched' }).text)
      .toBe('模型服务拒绝了这个请求。请核对后重试。');
    expect(failureCopy({ code: 'SERVICE_UNAVAILABLE', action: 'remove', dispatch: 'dispatched' }).text)
      .toBe('模型网关 Magpie 没有响应。');
    expect(failureCopy({ code: 'CALLER_NOT_AUTHORIZED', action: 'remove', dispatch: 'dispatched' }).text)
      .toBe('当前身份不能管理本机模型账号。');
  });
});

describe('input checks', () => {
  it('accepts provider names the contract pattern accepts', () => {
    expect(validProviderName('openai')).toBe(true);
    expect(validProviderName('kimi-coding.v2_x')).toBe(true);
    expect(validProviderName('')).toBe(false);
    expect(validProviderName('-lead')).toBe(false);
    expect(validProviderName('has space')).toBe(false);
    expect(validProviderName('a'.repeat(129))).toBe(false);
  });

  it('accepts only http(s) callback addresses up to 16384 bytes', () => {
    expect(validCallbackUrl('http://localhost:1455/auth/callback?code=x')).toBe(true);
    expect(validCallbackUrl('https://example.test/cb')).toBe(true);
    expect(validCallbackUrl('javascript:alert(1)')).toBe(false);
    expect(validCallbackUrl('localhost:1455/cb')).toBe(false);
    expect(validCallbackUrl(`https://e.test/${'x'.repeat(16384)}`)).toBe(false);
  });

  it('accepts only credential-free https verification links', () => {
    expect(safeVerificationUrl('https://example.test/device')).toBe('https://example.test/device');
    expect(safeVerificationUrl('http://example.test/device')).toBeNull();
    expect(safeVerificationUrl('https://user:pass@example.test/device')).toBeNull();
    expect(safeVerificationUrl('javascript:alert(1)')).toBeNull();
    expect(safeVerificationUrl('')).toBeNull();
    expect(safeVerificationUrl(null)).toBeNull();
  });
});
