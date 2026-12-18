import { modelBindingStateOf } from '../api/model-binding';
import type { AgentPorts } from './agent-ports';

export interface DeviceBinding {
  readonly engine: 'codex' | 'claude' | 'pi';
  readonly agent: string;
  readonly member: string;
  readonly model: string;
}

export async function readDeviceBindings(ports: AgentPorts, signal: AbortSignal) {
  const { list, cellGet } = ports.edit;
  const { readMember } = ports.model;
  if (!list) throw new Error('当前连接无法读取本机 Agent。');
  const rows: DeviceBinding[] = [];
  let partial = false;
  for (const agent of await list()) {
    signal.throwIfAborted();
    const name = agent.agentId;
    if (!name || !cellGet || !readMember) {
      partial = true;
      continue;
    }
    try {
      const { cell } = await cellGet(name);
      for (const { role, ref } of cell.members) {
        if (role !== 'harness') continue;
        signal.throwIfAborted();
        const status = await readMember({ name, member: ref });
        const state = modelBindingStateOf(status);
        if (status.agentId !== name || status.member !== ref || status.cell.revision !== cell.revision
            || status.cleanupPending || state.kind === 'configuring' || state.kind === 'conflict') {
          partial = true;
          continue;
        }
        if (state.kind !== 'configured') continue;
        const { harness, model } = state.configuration;
        if (harness === 'jev') continue;
        if (status.cell.intentMatches !== true || !model || !['codex', 'claude', 'pi'].includes(harness)) {
          partial = true;
          continue;
        }
        rows.push({ engine: harness, model, agent: agent.displayName || agent.actor, member: ref });
      }
    } catch {
      partial = true;
    }
  }
  return { rows, partial };
}
