import { useEffect, useRef, useState } from 'react';
import type { AgentDirectoryRow } from '../api';
import { startFailureMessage, toAgentRequestError } from '../api/agent-writes';
import type { AgentModelConfiguration, AgentModelStatus } from '../api/model-binding';
import type { AgentEditViewModel } from '../edit/agent-edit-view-model';
import { draftFromCell, effectiveEntry, type CellDocument, type CellDraft } from '../edit/cell-draft';
import type { ModelEdits } from '../edit/model/publication';
import type { AgentEditControllerInput } from '../edit/use-agent-edit-controller';
import { harnessChoiceHint, prepareLaunch, START_REFRESH } from './prepare';

interface Editing {
  readonly base: CellDocument | null;
  readonly draft: CellDraft;
  readonly modelEdits: ModelEdits;
  readonly modelStatus: Readonly<Partial<Record<string, AgentModelStatus>>>;
  readonly agentDirectory: readonly AgentDirectoryRow[] | null;
}

interface Saved {
  readonly agent: AgentDirectoryRow;
  readonly selection: AgentModelConfiguration;
  readonly cell: CellDocument;
}

type Progress = NonNullable<AgentEditViewModel['firstStart']>;
type Pending = { readonly saved: Saved; readonly progress: Progress };
type Approve = Parameters<typeof prepareLaunch>[0]['approve'];

const CHECK: Progress = { state: 'check', message: '还无法确认是否已启动，请核对运行状态。' };
const CHANGED: Progress = { state: 'changed', message: 'Agent 或模型设置已变化，请返回设置核对。' };
const UNSETTLED = new Set([
  'SUBMIT_OUTCOME_UNKNOWN', 'LIFECYCLE_OPERATION_UNSETTLED', 'AGENT_LAUNCH_IN_PROGRESS',
  'AGENT_ALREADY_RUNNING', 'AGENT_DESTROY_SETTLEMENT_UNKNOWN', 'DOMAIN_COMMAND_TIMEOUT',
  'LIFECYCLE_OPERATION_TIMEOUT', 'LIFECYCLE_COMPENSATION_TIMEOUT', 'HARNESS_COMPLETION_HANDOFF_FAILED',
]);

function mainAgent(rows: readonly AgentDirectoryRow[] | null, agentId: string) {
  const main = rows?.filter(row => row.main);
  const row = main?.[0];
  if (!row?.uri || main?.length !== 1 || row.agentId !== agentId
      || rows?.some(other => other !== row && (other.uri === row.uri || other.agentId === agentId))) return null;
  return row;
}

function firstSelection(state: Editing, agentId: string) {
  const agent = mainAgent(state.agentDirectory, agentId);
  if (!agent || agent.runState.runtime === 'online' || agent.runState.starting || !state.base
      || !harnessChoiceHint(state.base, agent.preferredHarness, agent.actor)
      || effectiveEntry(draftFromCell(state.base)) !== agent.uri || effectiveEntry(state.draft) !== agent.uri) return;
  const selection = state.modelEdits[agent.uri];
  const seen = state.modelStatus[agent.uri];
  if (Object.keys(state.modelEdits).length !== 1 || !selection?.model.trim() || !seen || seen.binding
      || seen.cleanupPending || seen.operation?.phase === 'prepared' || seen.member !== agent.uri
      || seen.agentId !== agentId || seen.cell.revision !== state.base.revision) return;
  return { agent, selection };
}

export function useFirstStart(input: AgentEditControllerInput, state: Editing, approve: Approve, reload: () => Promise<void>) {
  const { ports, modelPorts, shell } = input;
  const id = input.mode.kind === 'edit' ? input.mode.agentId : null;
  const [pending, setPending] = useState<Pending>();
  const generation = useRef(0);
  const busy = useRef(false);
  const epoch = generation.current;
  useEffect(() => {
    setPending(undefined);
    busy.current = false;
    return () => { generation.current += 1; };
  }, [id, ports, modelPorts]);

  async function run(saved: Saved, checkOnly: boolean) {
    if (busy.current || epoch !== generation.current || !id || !ports?.list || !ports.cellGet || !ports.start || !modelPorts?.readMember) return;
    const { list, cellGet, start } = ports;
    const { readMember } = modelPorts;
    const { agent, cell, selection } = saved;
    const attempt = ++generation.current;
    const active = () => generation.current === attempt;
    let baseline = agent;
    const report = (progress: Progress) => { if (active()) setPending({ saved: { ...saved, agent: baseline }, progress }); };
    const failed = (message: string) => report({ state: 'failed', message });
    const current = async () => {
      const [rows, latest] = await Promise.all([list(), cellGet(id)]);
      const row = mainAgent(rows, id);
      if (!active() || !row || row.uri !== agent.uri || latest.cell.cellId !== cell.cellId
          || latest.cell.revision !== cell.revision || effectiveEntry(draftFromCell(latest.cell)) !== agent.uri) {
        report(CHANGED);
        return null;
      }
      if (row.runState.runtime === 'online') {
        if (row.runState.summaryState !== 'normal') {
          report(CHECK);
          return null;
        }
        setPending(undefined);
        shell.toast('模型设置已保存，' + row.displayName + ' 已在线。');
        shell.navigate(input.chatAfterStart?.(row.uri) ?? { page: 'chat', targetUri: row.uri });
        return null;
      }
      return row;
    };
    busy.current = true;
    report({ state: 'starting', message: checkOnly ? '正在核对运行状态…' : '正在准备启动…' });
    let submitted = checkOnly;
    try {
      const before = await current();
      if (!before || !active()) return;
      if (before.runState.starting) return report(CHECK);
      let observed = before;
      if (!checkOnly) {
        baseline = before;
        const launch = await prepareLaunch({
          agent: before, name: id, cell, readCell: cellGet, approve, active, readMember, expectedModel: selection,
        });
        if (!active()) return;
        if ('reason' in launch) return launch.reason === START_REFRESH ? report(CHANGED) : failed(launch.reason);
        submitted = true;
        let accepted = false;
        try {
          accepted = (await start(id, launch.options)).accepted;
        } catch (error) {
          const failure = toAgentRequestError(error);
          if (failure.dispatch !== 'unknown' && !UNSETTLED.has(failure.code)) {
            const { text, tone } = startFailureMessage(failure);
            const row = (await list().catch(() => null))?.find(item => item.uri === agent.uri);
            return tone === 'status' && row?.runState.starting ? report({ state: 'check', message: text }) : failed(text);
          }
        }
        if (!active()) return;
        report({ state: 'starting', message: '正在核对运行状态…' });
        for (const delay of (accepted ? [0, 250, 500, 1000, 2000] : [0])) {
          if (delay) await new Promise(resolve => setTimeout(resolve, delay));
          if (!active()) return;
          const row = await current();
          if (!row || !active()) return;
          observed = row;
          if (row.startupFailure && row.startupFailure.operationId !== before.startupFailure?.operationId) break;
        }
      }
      const failure = observed.startupFailure;
      if (failure && failure.operationId !== baseline.startupFailure?.operationId) return failed(failure.message);
      report(CHECK);
    } catch {
      if (submitted) report(CHECK);
      else failed('无法核对设置，本次没有启动。');
    } finally {
      if (active()) busy.current = false;
    }
  }

  const choice = id && !pending && ports?.start && ports.list && ports.cellGet && modelPorts?.readMember && firstSelection(state, id);
  const progress = pending?.progress;
  return {
    progress,
    offer: choice ? (cell: CellDocument) => run({ ...choice, cell }, false) : undefined,
    actions: pending && progress && progress.state !== 'starting' ? {
      ...(progress.state === 'failed' || progress.state === 'check'
        ? { onResumeStart: () => { void run(pending.saved, progress.state === 'check'); } } : {}),
      onDismissStart: () => {
        if (busy.current || epoch !== generation.current) return;
        generation.current += 1;
        setPending(undefined);
        void reload();
      },
    } : {},
  };
}
