// @vitest-environment node
// P2 (2026-12-09)：avatar.* 六个方法声明错误码的机械覆盖与文案约束测试。
// 直接读取 contract/daemon-request/openapi.json，断言每码有专属文案、不称成功/已受理、
// 结算未知类含「结果未知」、未送达类含「未执行/未送达」，且不回显原始 message、不含「不支持」。
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import {
  DomainError,
  MethodRefusedError,
  TransportError,
  type DispatchState,
  type RequestDiagnostics,
} from '../../../src/client';
import {
  AVATAR_DECLARED_ERROR_TEXT,
  AVATAR_IMAGE_RULE,
  avatarFailureMessage,
} from '../../../src/features/avatar';

const contractPath = fileURLToPath(
  new URL('../../../../contract/daemon-request/openapi.json', import.meta.url),
);

const document = JSON.parse(await readFile(contractPath, 'utf8'));

interface ContractEntry {
  readonly name: string;
  readonly errors: readonly { readonly code: string }[];
}

function declaredCodes(method: string): readonly string[] {
  const entry = (document['x-mobe-methods'] as readonly ContractEntry[]).find(
    (candidate) => candidate.name === method,
  );
  expect(entry, `${method} must stay declared in the contract`).toBeTruthy();
  return (entry as ContractEntry).errors.map((error) => error.code);
}

const UNKNOWN_OUTCOME_CODES: ReadonlySet<string> = new Set([
  'SUBMIT_OUTCOME_UNKNOWN',
  'LIFECYCLE_OPERATION_UNSETTLED',
  'LIFECYCLE_OPERATION_TIMEOUT',
  'LIFECYCLE_COMPENSATION_TIMEOUT',
  'DOMAIN_COMMAND_TIMEOUT',
  'AGENT_DESTROY_SETTLEMENT_UNKNOWN',
]);

const UNDELIVERED_CODES: ReadonlySet<string> = new Set([
  'PORT_CLOSING',
  'PORT_OVERLOADED',
  'SENDER_UNRESOLVED',
  'ACTOR_STOPPED_UNDELIVERED',
  'ACTOR_RESTARTED_UNDELIVERED',
  'ACTOR_QUARANTINED_UNDELIVERED',
]);

const AVATAR_METHODS = [
  'avatar.list',
  'avatar.set',
  'avatar.image.read',
  'avatar.image.upload.begin',
  'avatar.image.upload.append',
  'avatar.image.upload.commit',
] as const;

function diagnosticsOf(method: string, dispatch: DispatchState): RequestDiagnostics {
  return {
    method,
    requestId: null,
    status: dispatch === 'dispatched' ? 400 : null,
    dispatch,
    catalogDigest: null,
    attempts: 1,
    startedAt: 0,
    durationMs: 0,
  };
}

function domainError(method: string, code: string, message = 'contract error', dispatch: DispatchState = 'dispatched') {
  return new DomainError(code, message, null, diagnosticsOf(method, dispatch));
}

describe('avatar.* declared error codes have honest UI wording', () => {
  it.each(AVATAR_METHODS)('%s declared codes are mapped without claiming success or 不支持', (method) => {
    const codes = declaredCodes(method);
    const unmapped = codes.filter(
      (code) => typeof AVATAR_DECLARED_ERROR_TEXT[code] !== 'string' || AVATAR_DECLARED_ERROR_TEXT[code] === '',
    );
    expect(unmapped).toEqual([]);

    for (const code of codes) {
      const { text } = avatarFailureMessage(domainError(method, code));
      expect(text, `${method}:${code}`).not.toMatch(/成功|已受理|不支持/);
      if (UNKNOWN_OUTCOME_CODES.has(code)) {
        expect(text, `${method}:${code}`).toContain('结果未知');
      }
      if (UNDELIVERED_CODES.has(code)) {
        expect(text, `${method}:${code}`).toMatch(/未执行|未送达/);
      }
    }
  });

  it('returns 结果未知 when dispatch is unknown', () => {
    const domainUnknown = avatarFailureMessage(domainError('avatar.set', 'AVATAR_REVISION_CONFLICT', 'lost', 'unknown'));
    expect(domainUnknown.dispatch).toBe('unknown');
    expect(domainUnknown.text).toContain('结果未知');
    expect(domainUnknown.text).not.toMatch(/成功|已受理/);

    const transportUnknown = avatarFailureMessage(
      new TransportError('timeout', 'REQUEST_TIMEOUT', 'timed out', diagnosticsOf('avatar.set', 'unknown')),
    );
    expect(transportUnknown.dispatch).toBe('unknown');
    expect(transportUnknown.text).toContain('结果未知');
  });

  it('returns 结果未知 for non-ClientError values', () => {
    const plain = avatarFailureMessage(new Error('unexpected failure'));
    expect(plain.dispatch).toBe('unknown');
    expect(plain.text).toContain('结果未知');
    expect(plain.text).not.toContain('unexpected failure');

    const stringValue = avatarFailureMessage('raw-error-string');
    expect(stringValue.dispatch).toBe('unknown');
    expect(stringValue.text).toContain('结果未知');
  });

  it('never echoes raw error message sentinel into UI text', () => {
    const sentinel = 'avatar-secret-sentinel-4091';
    for (const method of AVATAR_METHODS) {
      for (const code of declaredCodes(method)) {
        const { text } = avatarFailureMessage(domainError(method, code, sentinel));
        expect(text, `${method}:${code}`).not.toContain(sentinel);
      }
    }
    const refused = avatarFailureMessage(new MethodRefusedError('avatar.set', 'METHOD_NOT_FOUND', sentinel));
    expect(refused.dispatch).toBe('not-dispatched');
    expect(refused.text).toContain('未执行');
    expect(refused.text).not.toMatch(/不支持|avatar-secret-sentinel-4091/);

    const fallback = avatarFailureMessage(domainError('avatar.set', 'UNDECLARED_AVATAR_CODE', sentinel));
    expect(fallback.text).toBe('操作未完成（UNDECLARED_AVATAR_CODE）。');
    expect(fallback.text).not.toContain(sentinel);
  });

  it('uses dedicated copy for AVATAR_REVISION_CONFLICT and PAYLOAD_TOO_LARGE', () => {
    const conflict = avatarFailureMessage(domainError('avatar.set', 'AVATAR_REVISION_CONFLICT'));
    expect(conflict.text).toContain('已被改过');
    expect(conflict.text).toContain('刷新');

    const tooLarge = avatarFailureMessage(domainError('avatar.image.upload.begin', 'PAYLOAD_TOO_LARGE'));
    expect(tooLarge.text).toBe(AVATAR_IMAGE_RULE);
  });
});
