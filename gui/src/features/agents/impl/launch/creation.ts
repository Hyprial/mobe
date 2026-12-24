import type { AgentDirectoryRow } from '../api';
import { startFailureMessage, toAgentRequestError, type AgentCreateOutcome, type AgentStartOptions } from '../api/agent-writes';
import type { AgentEditControllerInput, AgentEditPorts } from '../edit/use-agent-edit-controller';
import type { CellDocument } from '../edit/cell-draft';
import { prepareLaunch, type LaunchIdentity } from './prepare';

export interface CreatedAgent extends LaunchIdentity {
  readonly created?: boolean;
  readonly displayName?: string;
  readonly createdAtMs?: number | null;
  readonly orgMembership?: AgentCreateOutcome['orgMembership'];
}

export interface CreationResult {
  readonly agentId: string;
  readonly stable: boolean;
  readonly uri?: string;
  readonly title: string;
  readonly launch: string;
  readonly problems: readonly string[];
}

export async function identifyAgent(receipt: CreatedAgent, list: AgentEditPorts['list']) {
  if (receipt.agentId) return { ...receipt, agentId: receipt.agentId, stable: true };
  const rows = await list?.().catch(() => null);
  const matches = rows?.filter(row => row.actor === receipt.actor);
  if (!matches || matches.length !== 1) return null;
  const row = matches[0];
  if (!row.uri || (receipt.uri && row.uri !== receipt.uri)
      || (receipt.createdAtMs != null && receipt.createdAtMs !== row.createdAtMs)) return null;
  if (!row.agentId && (!receipt.uri || receipt.createdAtMs == null)) return null;
  return { ...receipt, uri: row.uri, agentId: row.agentId || row.actor, stable: Boolean(row.agentId), displayName: row.displayName };
}

export function confirmedRow(rows: readonly AgentDirectoryRow[], result: CreationResult) {
  const matches = rows.filter(row => row.agentId === result.agentId || row.uri === result.uri);
  const row = matches[0];
  return matches.length === 1 && row.agentId === result.agentId && row.uri === result.uri ? row : null;
}

export async function startCreatedAgent(
  input: AgentEditControllerInput, agent: CreatedAgent & { agentId: string }, cell: CellDocument | null,
  approve: (member: string, cwd: string) => Promise<boolean>, active: () => boolean, problems: string[],
) {
  const ports = input.ports;
  if (problems.length || !cell) return '设置未完成，未请求启动。';
  if (!ports?.start) {
    problems.push('当前连接无法启动 Agent。');
    return '';
  }
  let requested: AgentStartOptions | undefined;
  try {
    const launch = await prepareLaunch({ agent, name: agent.agentId, cell,
      readMember: input.modelPorts?.readMember, readCell: ports.cellGet, approve, active });
    if (!active()) return '';
    if ('reason' in launch) {
      problems.push('未启动。' + launch.reason);
      return '';
    }
    requested = launch.options;
    const outcome = await ports.start(agent.agentId, launch.options);
    if (outcome.accepted) return outcome.running ? '启动成功，运行中。' : '正在启动，尚未确认运行。';
    problems.push('启动未受理。');
  } catch (error) {
    const failure = startFailureMessage(toAgentRequestError(error),
      { harness: requested?.harness, name: requested?.agentName, member: requested?.member, cwd: requested?.cwd });
    problems.push(failure.dispatch === 'unknown' ? '启动结果未知，请核对运行状态。' : '启动未完成。' + failure.text);
  }
  return '';
}
