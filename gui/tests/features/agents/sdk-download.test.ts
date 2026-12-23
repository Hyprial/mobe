/**
 * #2237 (2026-12-23): what the GUI says while an Agent waits for claude-agent-sdk, and after that download failed.
 * - Every message is the one the daemon gives in `agent.list` or `agent.cell.get`; its text is pinned on the daemon side
 *   by `tests/daemon/status/test_download_moments.py` and `replacement/test_apply_when_ready.py`.
 * - The states come from `runState.starting` and the member's phase; other words in a message change none of them.
 * - The rows go through the real mapping (`createAgentsApi`) into the real view models. No live daemon is involved.
 */
import { describe, expect, it } from 'vitest';

import { DomainError } from '../../../src/client';
import type { AgentCellGetResult } from '../../../src/client/generated/types';
import { startFailureMessage, toAgentRequestError } from '../../../src/features/agents/impl/api/agent-writes';
import { createRuntimeActionHandler } from '../../../src/features/agents/impl/api/contract-gateway';
import { dependencyNote } from '../../../src/features/agents/impl/api/dependency-note';
import { draftFromCell } from '../../../src/features/agents/impl/edit/cell-draft';
import { buildAgentEditViewModel, type AgentEditSource } from '../../../src/features/agents/impl/edit/agent-edit-view-model';
import { buildAgentPanelViewModel, type AgentPanelSource } from '../../../src/features/agents/impl/panel/agent-panel-view-model';
import { mainAgentOf } from '../../../src/features/chat/impl/main-agent/main-agent';
import { createTestAgentsApi } from '../../unified-backend/agents-test-client';

const WAITING = '正在下载依赖 claude-agent-sdk，完成后自动启动；进度见 mobe agent top';
const CHECKING = '正在检查依赖 claude-agent-sdk，完成后自动启动；进度见 mobe agent top';
const BACKGROUND = '正在下载依赖 claude-agent-sdk，下载在后台继续，完成后请再次启动';
const INTERRUPTED = '上次启动时依赖 claude-agent-sdk 没有下载完，请手动启动';
const GAVE_UP = '下载依赖 claude-agent-sdk 失败，请手动启动：网络错误';
const OLD_WHILE_DOWNLOADING = '新设置还没生效，仍在使用旧设置：正在下载依赖 claude-agent-sdk，下载完成后会自动应用';
const OLD_AFTER_FAILURE = '新设置未生效，仍在使用旧设置：下载依赖 claude-agent-sdk 失败（网络错误）。请处理后停止并重新启动该 Agent';
const STOPPED_MEMBER = '成员 w1 已停止：下载依赖 claude-agent-sdk 失败（没有权限）';
const INTERRUPTED_MEMBER = '成员 w1 已停止：上次启动时依赖 claude-agent-sdk 没有下载完';
const GENERAL = '启动失败：运行程序未就绪，请检查配置后重新启动。';
const STARTING = { state: 'starting', certainty: 'observed', observationHealth: 'current' };
const STOPPED = { state: 'not-running', certainty: 'observed', observationHealth: 'current' };

function listed(runState: object, message: string | null) {
  return {
    actor: 'mobe', agentId: 'a.main', uri: 'agent:owner:node:mobe', owner: 'owner', machine: 'node', main: true,
    provider: null, model: null, harness: null, preferredHarness: 'claude', lastHarness: 'claude', runState,
    ...(message === null ? {} : { startupFailure: { operationId: 'restore:h:foo:1', code: 'HARNESS_START_FAILED', message } }),
  };
}

function apiWith(row: object, cell?: AgentCellGetResult) {
  return createTestAgentsApi({
    async request(method: string) {
      if (method === 'agent.list') return { ok: true, agents: [row], agentsWithoutRoutine: [] };
      if (method === 'agent.cell.get' && cell) return cell;
      throw new Error(`unexpected method ${method}`);
    },
  });
}

async function rowOf(runState: object, message: string | null) {
  const [row] = await apiWith(listed(runState, message)).list();
  return row;
}

function panelOf(row: Awaited<ReturnType<typeof rowOf>>) {
  const source: AgentPanelSource = {
    status: 'ready', error: null, agentId: 'a.main', row, cell: null, avatar: { look: null, image: null },
    tab: 'settings', library: null, toggling: null, rename: null, now: 0,
  };
  return buildAgentPanelViewModel(source);
}

const statusLine = (row: Awaited<ReturnType<typeof rowOf>>) => panelOf(row).statusLine;

function refused(message: string, lastError: string | null = null) {
  return new DomainError('HARNESS_START_FAILED', message, { lastError }, {
    method: 'agent.start', requestId: 'r', status: 200, catalogDigest: null, attempts: 1, startedAt: 0,
    durationMs: 1, dispatch: 'dispatched',
  });
}

function cellResult(member: { phase: 'failed' | 'missing' | 'ready' | 'starting'; lastError: string | null }, effectiveRevision: number): AgentCellGetResult {
  return {
    ok: true,
    cell: {
      cellId: 'c.1', revision: 1, members: [{ ref: 'foo', role: 'harness' }],
      params: { 'cell.members': { foo: { kind: 'claude' } } },
    },
    snapshot: {
      activeWork: null, cellId: 'c.1', completedWork: 0, connections: [], effectiveDocumentDigest: '',
      effectiveRevision, entryMember: 'foo', epoch: 'e', failOpen: null, lastTerminal: null,
      members: [{
        kind: 'claude', name: 'foo', policyDigest: null, policyRevision: null, role: 'harness',
        running: member.phase === 'ready', workId: null, ...member,
      }],
      observedDocumentDigest: 'd', queuedWork: 0, reason: member.lastError, revision: 1, sequence: 1,
      sourceStale: false, state: member.phase === 'ready' ? 'active' : 'degraded', updatedAtMs: 1,
    },
  };
}

async function memberOf(result: AgentCellGetResult, onlineMembers: readonly string[] = []) {
  const got = await apiWith(listed(STOPPED, null), result).cellGet!('foo');
  const source: AgentEditSource = {
    mode: { kind: 'edit', agentId: 'foo' }, status: 'ready', tab: 'run', base: got.cell, snapshot: got.snapshot,
    draft: draftFromCell(got.cell), agentId: 'foo', displayName: 'Foo', baseDisplayName: 'Foo',
    look: { shape: 'bean', hue: 'blue' }, baseLook: { shape: 'bean', hue: 'blue' }, image: null, ownerName: 'Alice',
    responsibilitySupported: true, readOnlyStructure: false, adapters: [], routes: {}, cwd: '',
    startAfterCreate: true, onlineMembers, runState: null, editor: null, review: false, publish: { state: 'idle' },
  };
  const model = buildAgentEditViewModel(source);
  return { snapshot: got.snapshot, row: model.members.harness[0] };
}

describe('an Agent that waits for claude-agent-sdk', () => {
  it.each([
    ['download', STARTING, WAITING, '正在下载依赖 claude-agent-sdk，完成后自动启动'],
    ['check', STARTING, CHECKING, '正在检查依赖 claude-agent-sdk，完成后自动启动'],
  ])('is starting and never failed: %s', async (_, runState, message, note) => {
    const row = await rowOf(runState, message);
    expect(row.runState).toMatchObject({ runtime: 'unknown', starting: true, runtimeDetail: note });
    expect(row.startupFailure).toBeUndefined();
    expect(statusLine(row)).toBe(note);
    expect(mainAgentOf([row])).toMatchObject({ setup: 'start', stopped: null, startNote: note });
    expect(panelOf(row).enabled).toMatchObject({ checked: true, busy: false, blocked: false });
  });

  it.each(['依赖准备中，请稍候', GAVE_UP, 'exit 1'])('is starting with any other words: %s', async (message) => {
    const row = await rowOf(STARTING, message);
    expect(row.runState.starting).toBe(true);
    expect(row.startupFailure).toBeUndefined();
    expect(mainAgentOf([row])).toMatchObject({ setup: 'start', stopped: null });
    expect(panelOf(row).enabled.checked).toBe(true);
  });

  it('shows an ordinary start in the panel when there is no dependency note', async () => {
    const row = await rowOf(STARTING, null);

    expect(row.runState).toMatchObject({ runtime: 'unknown', starting: true, runtimeDetail: '启动中' });
    expect(statusLine(row)).toBe('启动中');
  });

  it.each([
    ['interrupted by the end of the daemon', INTERRUPTED],
    ['given up', GAVE_UP],
  ])('is failed with the reason and the way out: %s', async (_, message) => {
    const row = await rowOf(STOPPED, message);
    expect(row.runState.runtime).toBe('offline');
    expect(row.startupFailure).toEqual({ operationId: 'restore:h:foo:1', message });
    expect(statusLine(row)).toBe(message);
    expect(mainAgentOf([row])).toMatchObject({ setup: 'start', stopped: 'failed', startNote: message });
    expect(panelOf(row).enabled.checked).toBe(false);
  });

  it('keeps the sentence of a refused start whose download goes on, and starts nothing by itself', async () => {
    const row = await rowOf(STOPPED, BACKGROUND);
    expect(row.startupFailure).toEqual({ operationId: 'restore:h:foo:1', message: BACKGROUND });
    expect(statusLine(row)).toBe(BACKGROUND);
    expect(mainAgentOf([row])).toMatchObject({ setup: 'start', stopped: 'failed', startNote: BACKGROUND });
    expect(panelOf(row).enabled.checked).toBe(false);
  });

  it('says nothing about the download once the Agent runs', async () => {
    const row = await rowOf({ state: 'idle', certainty: 'observed', observationHealth: 'current' }, WAITING);
    expect(row.runState.runtime).toBe('online');
    expect(statusLine(row)).toBe('运行中 · 本机');
    expect(mainAgentOf([row])).toMatchObject({ setup: null, stopped: null });
    expect(mainAgentOf([row])).not.toHaveProperty('startNote');
  });

  it('leaves every other start failure with the general sentence', async () => {
    const row = await rowOf(STOPPED, 'spawn /home/alice/bin/claude: exit 1');
    expect(row.startupFailure).toEqual({ operationId: 'restore:h:foo:1', message: GENERAL });
    expect(statusLine(row)).toBe('已停止');
    expect(mainAgentOf([row])).not.toHaveProperty('startNote');
  });
});

describe('the sentence', () => {
  it.each([
    [`${GAVE_UP}；https://user:secret@index.test/simple /home/alice/.cache`, GAVE_UP],
    ['下载依赖 claude-agent-sdk 失败，请手动启动：https://user:secret@index.test/simple', '下载依赖 claude-agent-sdk 失败，请手动启动'],
    ['下载依赖 claude-agent-sdk 失败，请手动启动：/home/alice/.cache/uv 网络错误', '下载依赖 claude-agent-sdk 失败，请手动启动'],
    [STOPPED_MEMBER, STOPPED_MEMBER],
    [INTERRUPTED_MEMBER, INTERRUPTED_MEMBER],
    ['uv: error at https://user:secret@index.test/simple', null],
    [undefined, null],
  ])('passes no address, path or credential: %s', (text, note) => {
    expect(dependencyNote(text)).toBe(note);
  });

  it.each([
    ['message', BACKGROUND, null, `${BACKGROUND}。`, 'status'],
    ['message', 'harness.ensure failed: 正在下载依赖 claude-agent-sdk 1.2.3，完成后自动启动', null,
      '正在下载依赖 claude-agent-sdk 1.2.3，完成后自动启动。', 'status'],
    ['last error', 'harness start failed', GAVE_UP, `${GAVE_UP}。`, 'error'],
    ['neither', 'harness start failed', 'exit 1', GENERAL, 'error'],
  ])('answers a refused start from the %s: %s', async (_, message, lastError, text, tone) => {
    const error = refused(message, lastError);
    expect(startFailureMessage(toAgentRequestError(error))).toMatchObject({ tone, text });
    const api = createTestAgentsApi({ async request() { throw error; } });
    expect(await createRuntimeActionHandler(api)!('start', 'foo', {})).toMatchObject({ tone, text, dispatched: true });
  });
});

describe('the member of the cell', () => {
  it.each([
    ['still runs with its old settings', OLD_WHILE_DOWNLOADING, 'missing', 'online'],
    ['still runs after the download failed', OLD_AFTER_FAILURE, 'missing', 'online'],
    ['waits for its first start', WAITING, 'starting', 'starting'],
    ['waits, said with other words', '依赖准备中', 'starting', 'starting'],
    ['was given up', GAVE_UP, 'failed', 'failed'],
    ['is a stopped declared one', STOPPED_MEMBER, 'failed', 'failed'],
    ['failed for another reason', 'exit 1', 'failed', 'failed'],
  ] as const)('%s', async (_, lastError, phase, runtime) => {
    const { row } = await memberOf(cellResult({ phase, lastError }, 1), runtime === 'online' ? ['foo'] : []);
    expect(row).toMatchObject({ runtime, lastError });
  });

  it('is shown for a cell that never took effect (effectiveRevision 0)', async () => {
    const waiting = await memberOf(cellResult({ phase: 'starting', lastError: WAITING }, 0));
    expect(waiting.snapshot?.effectiveRevision).toBe(0);
    expect(waiting.row).toMatchObject({ runtime: 'starting', lastError: WAITING });
    const missing = await memberOf(cellResult({ phase: 'missing', lastError: null }, 0));
    expect(missing.row).toMatchObject({ runtime: 'uncreated', lastError: null });
  });
});
