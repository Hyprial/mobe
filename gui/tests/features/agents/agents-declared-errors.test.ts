// @vitest-environment node
// implG3 (2026-11-02)：create/stop 契约声明错误码的机械覆盖测试。
// 直接读取 contract/daemon-request/openapi.json 的声明错误集，逐一断言：
// 1. 每个声明 code 都有专属文案（不落通用兜底）；
// 2. 错误文案绝不含「成功」；
// 3. 结算未知类 code 文案含「结果未知」；未送达类含「未执行/未送达」；
// 4. SUBMIT_OUTCOME_UNKNOWN 的 operationId（error.data）出现在文案中。
// implS2 (2026-11-02, second submission)：agent.start 重新入契约（66 码）；
// start 的 SUBMIT_OUTCOME_UNKNOWN 文案是「启动受理结果未知」，不再沿用 stop 前缀。
// 读方法的失败文案表已随无消费者的 readFailureMessage 删除（2026-11-14）。
// P2 (2026-12-09)：追加 agent.cell.{get,update}、agent.rename、agent.destroy{.preview}、
// agent.list、adapter.{list,routes.list}、agent.library.list 九个方法的逐码覆盖、
// cellUpdateFailureMessage 与 methodFailureMessage 专项用例（只增不减）。
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import {
  AgentRequestError,
  agentFailureMessage,
  cellUpdateFailureMessage,
  methodFailureMessage,
  startFailureMessage,
  ADAPTER_DECLARED_ERROR_TEXT,
  CELL_GET_DECLARED_ERROR_TEXT,
  CELL_UPDATE_DECLARED_ERROR_TEXT,
  CREATE_DECLARED_ERROR_TEXT,
  DESTROY_DECLARED_ERROR_TEXT,
  LIBRARY_DECLARED_ERROR_TEXT,
  LIST_DECLARED_ERROR_TEXT,
  RENAME_DECLARED_ERROR_TEXT,
  RESET_DECLARED_ERROR_TEXT,
  RESPONSIBILITY_MAX_LENGTH,
  RESPONSIBILITY_TOO_LONG_TEXT,
  START_DECLARED_ERROR_TEXT,
  STOP_DECLARED_ERROR_TEXT,
} from '../../../src/features/agents/impl/api/agent-writes';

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

const CREATE_CODES = declaredCodes('agent.create');
const STOP_CODES = declaredCodes('agent.stop');
const START_CODES = declaredCodes('agent.start');

it.each([agentFailureMessage, startFailureMessage])('dispatched parameter refusals do not claim the request was unsent', (project) => {
  const result = project(new AgentRequestError('INVALID_ARGUMENT', 'invalid cwd', 'dispatched'));
  expect(result.dispatch).toBe('dispatched');
  expect(result.text).toContain('参数未通过校验');
  expect(result.text).not.toContain('未发送');
});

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

function messageFor(code: string, data: unknown = null) {
  return agentFailureMessage(
    new AgentRequestError(code, 'contract error', 'dispatched', data, true),
  );
}

describe.each([
  ['agent.create', CREATE_CODES, CREATE_DECLARED_ERROR_TEXT],
  ['agent.stop', STOP_CODES, STOP_DECLARED_ERROR_TEXT],
] as const)('%s declared error codes have honest UI wording', (_method, codes, map) => {
  it('every declared code has a dedicated mapped text (no generic fallback)', () => {
    const unmapped = codes.filter((code) => typeof map[code] !== 'string' || map[code] === '');
    expect(unmapped).toEqual([]);
  });

  it('no mapped text claims success', () => {
    for (const code of codes) {
      const { text } = messageFor(code);
      expect(text, code).not.toMatch(/成功/);
      expect(text, code).not.toMatch(/已受理/);
    }
  });

  it('settlement-unknown codes keep the 结果未知 wording', () => {
    for (const code of codes.filter((candidate) => UNKNOWN_OUTCOME_CODES.has(candidate))) {
      const { text } = messageFor(code);
      expect(text, code).toContain('结果未知');
    }
  });

  it('undelivered codes keep the 未执行/未送达 wording', () => {
    for (const code of codes.filter((candidate) => UNDELIVERED_CODES.has(candidate))) {
      const { text } = messageFor(code);
      expect(text, code).toMatch(/未执行|未送达/);
    }
  });
});

describe('SUBMIT_OUTCOME_UNKNOWN operationId honesty', () => {
  it('the declared data.operationId survives into the UI text', () => {
    const { text, dispatch } = messageFor('SUBMIT_OUTCOME_UNKNOWN', {
      operationId: 'op-123',
    });
    expect(text).toContain('结果未知');
    expect(text).toContain('op-123');
    expect(dispatch).toBe('dispatched');
  });

  it('without data the text stays honest and never claims success', () => {
    const { text } = messageFor('SUBMIT_OUTCOME_UNKNOWN');
    expect(text).toContain('结果未知');
    expect(text).not.toMatch(/成功|已受理/);
  });
});

describe('agent.start declared error codes have honest UI wording (implS2)', () => {
  it.each([
    ['MODEL_SESSION_BUSY', /会话.*占用/],
    ['MODEL_RESUME_MISMATCH', /模型配置.*不一致/],
    ['MODEL_COMBINATION_UNSUPPORTED', /组合不受支持/],
    ['MODEL_AUTH_UNAVAILABLE', /无法取得.*凭据/],
  ] as const)('%s explains the refusal without exposing diagnostics or asserting an unknown result', (code, reason) => {
    const error = new AgentRequestError(code, 'private-key-sentinel', 'dispatched', {
      lastError: 'private-key-sentinel',
    }, true);
    const result = startFailureMessage(error);
    expect(result.dispatch).toBe('dispatched');
    expect(result.text).toMatch(reason);
    expect(result.text).toContain('启动未完成');
    expect(result.text).not.toMatch(/private-key-sentinel|成功|已受理/);
    expect(startFailureMessage(new AgentRequestError(
      code, 'private-key-sentinel', 'unknown', null, true,
    )).text).toContain('结果未知');
  });

  it('a keyed Agent is told to remove the service secret or use a Magpie model', () => {
    const { text } = startFailureMessage(new AgentRequestError(
      'INTERACTIVE_KEY_CONNECTION_UNSUPPORTED', 'secret=not-for-ui', 'dispatched',
    ));
    expect(text).toContain('撤掉');
    expect(text).toContain('Magpie');
    expect(text).toContain('程序自己的登录');
    expect(text).not.toMatch(/先在运行它的电脑上登录|not-for-ui/);
  });

  it('missing runtime points to installation and daemon PATH without exposing raw errors', () => {
    const { text } = startFailureMessage(new AgentRequestError(
      'HARNESS_BINARY_MISSING', 'private-path-and-key-sentinel', 'dispatched', null, true,
    ));
    expect(text).toContain('没找到要启动的 所选运行程序');
    expect(text).toContain('安装');
    expect(text).toContain('PATH');
    expect(text).not.toMatch(/参数未通过|private-path-and-key-sentinel|结果未知/);
    expect(startFailureMessage(new AgentRequestError(
      'HARNESS_BINARY_MISSING', 'private-path-and-key-sentinel', 'unknown', null, true,
    )).text).toContain('结果未知');
  });

  it('DAEMON_NOT_READY stays undeclared and unmapped across the write corpus', () => {
    expect(CREATE_CODES).not.toContain('DAEMON_NOT_READY');
    expect(STOP_CODES).not.toContain('DAEMON_NOT_READY');
    expect(START_CODES).not.toContain('DAEMON_NOT_READY');
    expect(CREATE_DECLARED_ERROR_TEXT['DAEMON_NOT_READY']).toBeUndefined();
    expect(STOP_DECLARED_ERROR_TEXT['DAEMON_NOT_READY']).toBeUndefined();
    expect(START_DECLARED_ERROR_TEXT['DAEMON_NOT_READY']).toBeUndefined();
  });

  it('every declared code has a dedicated mapped text (no generic fallback)', () => {
    const unmapped = START_CODES.filter(
      (code) =>
        typeof START_DECLARED_ERROR_TEXT[code] !== 'string' ||
        START_DECLARED_ERROR_TEXT[code] === '',
    );
    expect(unmapped).toEqual([]);
  });

  it('no mapped text claims success', () => {
    for (const code of START_CODES) {
      const { text } = startFailureMessage(
        new AgentRequestError(code, 'contract error', 'dispatched', null, true),
      );
      expect(text, code).not.toMatch(/成功/);
    }
  });

  it('settlement-unknown codes keep the 结果未知 wording', () => {
    for (const code of START_CODES.filter((candidate) =>
      UNKNOWN_OUTCOME_CODES.has(candidate),
    )) {
      const { text } = startFailureMessage(
        new AgentRequestError(code, 'contract error', 'dispatched', null, true),
      );
      expect(text, code).toContain('结果未知');
    }
  });

  it('undelivered codes keep the 未执行/未送达 wording', () => {
    for (const code of START_CODES.filter((candidate) =>
      UNDELIVERED_CODES.has(candidate),
    )) {
      const { text } = startFailureMessage(
        new AgentRequestError(code, 'contract error', 'dispatched', null, true),
      );
      expect(text, code).toMatch(/未执行|未送达/);
    }
  });

  it('the start outcome-unknown text is start-specific with the operationId', () => {
    const { text } = startFailureMessage(
      new AgentRequestError(
        'SUBMIT_OUTCOME_UNKNOWN',
        'contract error',
        'dispatched',
        { operationId: 'op-start-1' },
        true,
      ),
    );
    expect(text).toContain('启动受理结果未知');
    expect(text).not.toContain('停止');
    expect(text).toContain('op-start-1');
  });

  it('AGENT_ALREADY_RUNNING exposes the running binding from error data', () => {
    const { text, runningBinding } = startFailureMessage(
      new AgentRequestError(
        'AGENT_ALREADY_RUNNING',
        'agent is already being served',
        'dispatched',
        {
          actor: 'agent:acme:n1:worker',
          existing: {
            actor: 'agent:acme:n1:worker',
            harness: 'claude',
            runtime: 'interactive',
            sessionId: null,
            boundAtMs: 1760000000000,
          },
        },
        true,
      ),
    );
    expect(text).toContain('已在运行');
    expect(runningBinding).toEqual({
      actor: 'agent:acme:n1:worker',
      harness: 'claude',
      runtime: 'interactive',
      sessionId: null,
      boundAtMs: 1760000000000,
    });
  });

  it.each([
    ['HARNESS_CREDENTIAL_MISSING', 'claude', 'claude 凭据缺失，启动未完成。'],
    ['HARNESS_CREDENTIAL_MISSING', 'codex', 'codex 凭据缺失，启动未完成。'],
    ['HARNESS_LAUNCH_UNTRUSTED', 'pi', 'pi 项目目录未被信任，启动未完成。'],
  ] as const)('%s names the harness from data.harness', (code, harness, expected) => {
    const error = new AgentRequestError(code, 'private-path-sentinel', 'dispatched', { harness }, true);
    expect(startFailureMessage(error)).toMatchObject({ dispatch: 'dispatched', text: expected });
  });

  it.each([
    ['HARNESS_CREDENTIAL_MISSING', /凭据缺失，启动未完成/],
    ['HARNESS_LAUNCH_UNTRUSTED', /项目目录未被信任，启动未完成/],
  ] as const)('%s without data.harness keeps the neutral text', (code, reason) => {
    const { text } = startFailureMessage(
      new AgentRequestError(code, 'contract error', 'dispatched', null, true),
    );
    expect(text).toMatch(reason);
  });

  it('no start text is keyed by a concrete harness or vendor name', () => {
    const retired = /CLAUDE_|CODEX_|PI_P2_|ANTHROPIC_|OPENAI_|GEMINI_/;
    expect(Object.keys(START_DECLARED_ERROR_TEXT).filter((code) => retired.test(code))).toEqual([]);
    for (const code of START_CODES) {
      const { text } = startFailureMessage(
        new AgentRequestError(code, 'contract error', 'dispatched', null, true),
      );
      expect(text, code).not.toMatch(retired);
    }
  });

  it('unknown dispatch stays 结果未知 and never claims success', () => {
    const { text, dispatch } = startFailureMessage(
      new AgentRequestError('DAEMON_ERROR', 'lost', 'unknown'),
    );
    expect(text).toContain('结果未知');
    expect(text).not.toMatch(/成功/);
    expect(dispatch).toBe('unknown');
  });
});

it('shows a definite model refusal without echoing raw diagnostics', () => {
  const error = new AgentRequestError('HARNESS_START_FAILED', 'configured Pi model is unavailable secret=not-for-ui', 'dispatched');
  expect(startFailureMessage(error)).toMatchObject({ dispatch: 'dispatched',
    text: '启动失败：未找到所选模型，请修改模型配置后重新启动。' });
});

const P2_METHOD_TABLES = [
  ['agent.cell.get', declaredCodes('agent.cell.get'), CELL_GET_DECLARED_ERROR_TEXT],
  ['agent.cell.update', declaredCodes('agent.cell.update'), CELL_UPDATE_DECLARED_ERROR_TEXT],
  ['agent.rename', declaredCodes('agent.rename'), RENAME_DECLARED_ERROR_TEXT],
  ['agent.destroy.preview', declaredCodes('agent.destroy.preview'), DESTROY_DECLARED_ERROR_TEXT],
  ['agent.destroy', declaredCodes('agent.destroy'), DESTROY_DECLARED_ERROR_TEXT],
  ['agent.reset.preview', declaredCodes('agent.reset.preview'), RESET_DECLARED_ERROR_TEXT],
  ['agent.reset', declaredCodes('agent.reset'), RESET_DECLARED_ERROR_TEXT],
  ['agent.list', declaredCodes('agent.list'), LIST_DECLARED_ERROR_TEXT],
  ['adapter.list', declaredCodes('adapter.list'), ADAPTER_DECLARED_ERROR_TEXT],
  ['adapter.routes.list', declaredCodes('adapter.routes.list'), ADAPTER_DECLARED_ERROR_TEXT],
  ['agent.library.list', declaredCodes('agent.library.list'), LIBRARY_DECLARED_ERROR_TEXT],
] as const;

describe.each(P2_METHOD_TABLES)('%s declared error codes have honest UI wording (P2)', (_method, codes, map) => {
  it('every declared code has a dedicated mapped text (no generic fallback)', () => {
    const unmapped = codes.filter((code) => typeof map[code] !== 'string' || map[code] === '');
    expect(unmapped).toEqual([]);
  });

  it('no mapped text claims success', () => {
    for (const code of codes) {
      const { text } = methodFailureMessage(
        map,
        new AgentRequestError(code, 'contract error', 'dispatched', null, true),
      );
      expect(text, code).not.toMatch(/成功/);
      expect(text, code).not.toMatch(/已受理/);
    }
  });

  it('settlement-unknown codes keep the 结果未知 wording', () => {
    for (const code of codes.filter((candidate) => UNKNOWN_OUTCOME_CODES.has(candidate))) {
      const { text } = methodFailureMessage(
        map,
        new AgentRequestError(code, 'contract error', 'dispatched', null, true),
      );
      expect(text, code).toContain('结果未知');
    }
  });

  it('undelivered codes keep the 未执行/未送达 wording', () => {
    for (const code of codes.filter((candidate) => UNDELIVERED_CODES.has(candidate))) {
      const { text } = methodFailureMessage(
        map,
        new AgentRequestError(code, 'contract error', 'dispatched', null, true),
      );
      expect(text, code).toMatch(/未执行|未送达/);
    }
  });
});

describe('P2 method failure projection specifics', () => {
  it('cellUpdateFailureMessage formats revision conflict with current revision', () => {
    const result = cellUpdateFailureMessage(
      new AgentRequestError('INVALID_ARGUMENT', 'raw-conflict-sentinel', 'dispatched', {
        expected: 3,
        current: 5,
      }),
    );
    expect(result.dispatch).toBe('dispatched');
    expect(result.text).toContain('r5');
    expect(result.text).not.toMatch(/成功|raw-conflict-sentinel/);
  });

  it('exports RESPONSIBILITY_MAX_LENGTH and RESPONSIBILITY_TOO_LONG_TEXT with 500', () => {
    expect(RESPONSIBILITY_MAX_LENGTH).toBe(500);
    expect(RESPONSIBILITY_TOO_LONG_TEXT).toContain('职责');
    expect(RESPONSIBILITY_TOO_LONG_TEXT).toContain('500');
    expect(RESPONSIBILITY_TOO_LONG_TEXT).toMatch(/未执行|未完成/);
    expect(RESPONSIBILITY_TOO_LONG_TEXT).not.toMatch(/成功|已受理|不支持/);
  });

  it('cellUpdateFailureMessage falls back to table text for non-conflict INVALID_ARGUMENT payloads without echoing message', () => {
    const plain = cellUpdateFailureMessage(
      new AgentRequestError('INVALID_ARGUMENT', 'raw-invalid-sentinel', 'dispatched', null),
    );
    expect(plain.text).toBe(CELL_UPDATE_DECLARED_ERROR_TEXT.INVALID_ARGUMENT);
    expect(plain.text).not.toContain('raw-invalid-sentinel');

    const fieldPayload = cellUpdateFailureMessage(
      new AgentRequestError('INVALID_ARGUMENT', 'raw-length-sentinel', 'dispatched', {
        field: 'params.responsibility',
        maxLength: 500,
      }),
    );
    expect(fieldPayload.text).toBe(CELL_UPDATE_DECLARED_ERROR_TEXT.INVALID_ARGUMENT);
    expect(fieldPayload.text).not.toContain('raw-length-sentinel');

    const malformed = cellUpdateFailureMessage(
      new AgentRequestError('INVALID_ARGUMENT', 'raw-invalid-sentinel', 'dispatched', {
        expected: 0,
        current: -1,
      }),
    );
    expect(malformed.text).toBe(CELL_UPDATE_DECLARED_ERROR_TEXT.INVALID_ARGUMENT);
    expect(malformed.text).not.toContain('raw-invalid-sentinel');
  });

  it('agent.rename AGENT_ERROR keeps the 结果未知 wording', () => {
    const { text } = methodFailureMessage(
      RENAME_DECLARED_ERROR_TEXT,
      new AgentRequestError('AGENT_ERROR', 'raw-rename-sentinel', 'dispatched', null, true),
    );
    expect(text).toContain('结果未知');
    expect(text).not.toContain('raw-rename-sentinel');
  });

  it('methodFailureMessage and cellUpdateFailureMessage stay 结果未知 when dispatch is unknown or non-AgentRequestError', () => {
    const unknownDispatch = methodFailureMessage(
      CELL_GET_DECLARED_ERROR_TEXT,
      new AgentRequestError('AGENT_NOT_FOUND', 'lost', 'unknown'),
    );
    expect(unknownDispatch.dispatch).toBe('unknown');
    expect(unknownDispatch.text).toContain('结果未知');

    const nonRequest = methodFailureMessage(CELL_GET_DECLARED_ERROR_TEXT, new Error('boom'));
    expect(nonRequest.dispatch).toBe('unknown');
    expect(nonRequest.text).toContain('结果未知');

    const cellUnknown = cellUpdateFailureMessage(
      new AgentRequestError('INVALID_ARGUMENT', 'lost', 'unknown', { expected: 1, current: 2 }),
    );
    expect(cellUnknown.dispatch).toBe('unknown');
    expect(cellUnknown.text).toContain('结果未知');
  });

  it('methodFailureMessage preserves operationId for SUBMIT_OUTCOME_UNKNOWN', () => {
    const adapterOutcome = methodFailureMessage(
      ADAPTER_DECLARED_ERROR_TEXT,
      new AgentRequestError('SUBMIT_OUTCOME_UNKNOWN', 'sentinel', 'dispatched', {
        operationId: 'op-route-7',
      }),
    );
    expect(adapterOutcome.text).toContain('结果未知');
    expect(adapterOutcome.text).toContain('op-route-7');
    expect(adapterOutcome.text).not.toContain('sentinel');

    const destroyOutcome = methodFailureMessage(
      DESTROY_DECLARED_ERROR_TEXT,
      new AgentRequestError('SUBMIT_OUTCOME_UNKNOWN', 'sentinel', 'dispatched', {
        operationId: 'op-destroy-9',
      }),
    );
    expect(destroyOutcome.text).toContain('结果未知');
    expect(destroyOutcome.text).toContain('op-destroy-9');

    const resetOutcome = methodFailureMessage(
      RESET_DECLARED_ERROR_TEXT,
      new AgentRequestError('SUBMIT_OUTCOME_UNKNOWN', 'sentinel', 'dispatched', { operationId: 'op-reset-3' }),
    );
    expect(resetOutcome.text).toContain('重置受理结果未知');
    expect(resetOutcome.text).toContain('op-reset-3');
  });

  it('routine unavailability during destroy does not claim that nothing was deleted', () => {
    const { text } = methodFailureMessage(
      DESTROY_DECLARED_ERROR_TEXT,
      new AgentRequestError('ROUTINE_UNAVAILABLE', 'sentinel', 'dispatched'),
    );
    expect(text).toBe('无法读取这个 Agent 的定时任务，删除没有完成。请恢复定时任务服务后重试。');
    expect(text).not.toContain('删除未执行');
    expect(text).not.toContain('sentinel');
  });

  it('reset refused to a non-local caller says so and that nothing was reset', () => {
    const { text } = methodFailureMessage(
      RESET_DECLARED_ERROR_TEXT,
      new AgentRequestError('LOCAL_OPERATOR_REQUIRED', 'sentinel', 'dispatched'),
    );
    expect(text).toContain('重置只能在这台电脑上发起');
    expect(text).toContain('重置未执行');
    expect(text).not.toContain('sentinel');
  });

  it('none of the new P2 error tables contain 不支持', () => {
    const newTables = [
      CELL_GET_DECLARED_ERROR_TEXT,
      CELL_UPDATE_DECLARED_ERROR_TEXT,
      RENAME_DECLARED_ERROR_TEXT,
      DESTROY_DECLARED_ERROR_TEXT,
      RESET_DECLARED_ERROR_TEXT,
      LIST_DECLARED_ERROR_TEXT,
      ADAPTER_DECLARED_ERROR_TEXT,
      LIBRARY_DECLARED_ERROR_TEXT,
    ];
    for (const table of newTables) {
      for (const [code, text] of Object.entries(table)) {
        expect(text, code).not.toContain('不支持');
      }
    }
  });

  it('no error message sentinel leaks into projected UI text', () => {
    const sentinel = 'raw-message-secret-sentinel-9821';
    for (const [, codes, map] of P2_METHOD_TABLES) {
      for (const code of codes) {
        const { text } = methodFailureMessage(
          map,
          new AgentRequestError(code, sentinel, 'dispatched', { lastError: sentinel }, true),
        );
        expect(text, code).not.toContain(sentinel);
      }
    }
    const addedStartCodes = [
      'INTERACTIVE_KEY_CONNECTION_UNSUPPORTED',
      'TERMINAL_STILL_FINISHING',
      'TERMINAL_HOST_UNAVAILABLE',
      'TERMINAL_SOCKET_PATH_TOO_LONG',
      'RESUME_AGENT_RESTORE_FAILED',
      'RESUME_SESSION_NOT_FOUND',
      'STRICT_RESUME_FAILED',
      'MODEL_CONFIGURATION_INCOMPLETE',
      'MODEL_CONFIGURATION_CONFLICT',
      'MODEL_CONFIGURATION_INVALID',
    ];
    for (const code of addedStartCodes) {
      const { text } = startFailureMessage(
        new AgentRequestError(code, sentinel, 'dispatched', {
          lastError: sentinel,
          restoreError: { code: 'RESUME_AGENT_RESTORE_FAILED', message: sentinel },
        }, true),
      );
      expect(text, code).toMatch(/启动未完成|未执行/);
      expect(text, code).not.toMatch(/成功|已受理|不支持/);
      expect(text, code).not.toContain(sentinel);
    }
    expect(START_DECLARED_ERROR_TEXT.MODEL_CONFIGURATION_INCOMPLETE).not.toContain('去成员页签');
  });
});

it('says to change the saved model first when another model was asked for, without the daemon text', () => {
  const failure = new AgentRequestError('MODEL_COMBINATION_UNSUPPORTED', 'daemon words group/work', 'dispatched',
    { phase: 'admission', reason: 'model-mismatch' });
  const { text } = startFailureMessage(failure, { harness: 'pi', name: 'worker' });
  expect(text).toContain('请先在成员页修改保存的模型，再启动。');
  expect(text).not.toContain('daemon words');
  expect(text).not.toContain('--model');
});

it('keeps the words of the other refusals under the same code', () => {
  const failure = new AgentRequestError('MODEL_COMBINATION_UNSUPPORTED', 'refused', 'dispatched',
    { phase: 'admission', reason: 'runtime-option' });
  expect(startFailureMessage(failure).text).toBe('当前运行程序与模型连接的组合不受支持，启动未完成。请调整配置。');
});
