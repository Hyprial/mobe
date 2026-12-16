import { useCallback, useEffect, useRef, useState } from 'react';
import type { ConfirmDialogProps } from '../../../../components/primitives';
import type { AgentStartOptions } from '../api/agent-writes';
import {
  MODEL_CONFIGURING_TEXT,
  MODEL_INTENT_CHANGED_TEXT,
  modelReadFailureText,
  type HarnessModelPorts,
} from '../api/model-binding';
import { draftFromCell, effectiveEntry, harnessRefs, type CellDocument, type CellDraft } from '../edit/cell-draft';

export interface LaunchIdentity {
  readonly actor: string;
  readonly agentId?: string | null;
  readonly uri?: string;
  readonly cwd?: string | null;
  readonly preferredHarness?: string | null;
}

interface LaunchInput {
  readonly agent: LaunchIdentity;
  readonly name: string;
  readonly cell: CellDocument;
  readonly readMember: HarnessModelPorts['readMember'];
  readonly readCell: ((name: string) => Promise<{ readonly cell: CellDocument }>) | undefined;
  readonly approve: (member: string, cwd: string) => Promise<boolean>;
  readonly active: () => boolean;
}

type Preparation = { readonly options: AgentStartOptions } | { readonly reason: string };

export const START_REFRESH = '成员配置发生变化，请刷新后核对入口和模型再启用。';
export const START_NO_MODEL = '请先在「成员」中为入口成员选择运行程序和模型，发布后再启用。';
export const START_NO_ENTRY = '请先在「成员」中选择入口成员，发布后再启用。';

export function keepCreatedEntry(initial: CellDraft, merged: CellDraft, uri?: string): CellDraft {
  const requested = harnessRefs(initial);
  const current = harnessRefs(merged);
  if (merged.entry !== null || requested.length !== 1 || current.length !== 2 || !uri || !current.includes(uri)
      || requested[0] === uri || !current.includes(requested[0]!)) return merged;
  return { ...merged, entry: requested[0]! };
}

export function useDirectoryApproval(scope: string) {
  const [dialog, setDialog] = useState<ConfirmDialogProps | null>(null);
  const pending = useRef<((approved: boolean) => void) | null>(null);
  useEffect(() => {
    setDialog(null);
    return () => {
      pending.current?.(false);
      pending.current = null;
    };
  }, [scope]);
  const approve = useCallback((member: string, cwd: string) => new Promise<boolean>((resolve) => {
    pending.current?.(false);
    pending.current = resolve;
    const settle = (approved: boolean) => {
      if (pending.current !== resolve) return;
      pending.current = null;
      setDialog(null);
      resolve(approved);
    };
    setDialog({
      open: true,
      title: '允许 Pi 在此目录运行？',
      body: `成员「${member}」将能在 ${cwd} 中读取和修改文件、执行命令。请只批准你信任的目录。`,
      confirmLabel: '允许并启动',
      cancelLabel: '取消启动',
      onConfirm: () => settle(true),
      onCancel: () => settle(false),
    });
  }), []);
  return { dialog, approve };
}

export async function prepareLaunch(input: LaunchInput): Promise<Preparation> {
  const { agent, name, cell, readMember, active } = input;
  const draft = draftFromCell(cell);
  const member = effectiveEntry(draft);
  if (!member) return { reason: harnessRefs(draft).length ? START_NO_ENTRY : START_NO_MODEL };
  const self = member === agent.uri;
  if (member === agent.actor && agent.uri && harnessRefs(draft).includes(agent.uri)) {
    return { reason: '入口成员与 Agent 同名，请换用独立的成员名再启用。' };
  }
  const data = draft.members.find((m) => m.ref === member)?.data;
  const kind = data?.kind;
  let harness = typeof kind === 'string' && kind ? kind : self ? agent.preferredHarness : null;
  let mode: AgentStartOptions['mode'] = 'headless';
  if (!readMember) return { reason: '未能读取成员的运行设置，请刷新后再启用。' };
  try {
    const status = await readMember({ name, member });
    if (!active() || status.member !== member || (agent.agentId && status.agentId !== agent.agentId)
        || status.cell.revision !== cell.revision) return { reason: START_REFRESH };
    if (status.operation?.phase === 'prepared' || status.cleanupPending) return { reason: MODEL_CONFIGURING_TEXT };
    if (status.binding === null && data?.model) return { reason: MODEL_INTENT_CHANGED_TEXT };
    if (status.binding) {
      if (status.cell.intentMatches !== true) return { reason: MODEL_INTENT_CHANGED_TEXT };
      ({ harness, mode } = status.binding.configuration);
    }
  } catch (error) {
    return { reason: modelReadFailureText(error) };
  }
  if (!harness) return { reason: START_NO_MODEL };
  const options = { ...(self ? {} : { member }), harness, mode };
  if (harness !== 'pi') return { options };
  if (!agent.cwd) return { reason: '未能读取 Pi 工作目录，请刷新后再启用。' };
  if (!active() || !await input.approve(self ? agent.actor : member, agent.cwd)) return { reason: '未授权 Pi 工作目录，本次没有启动。' };
  if (!active() || !input.readCell) return { reason: START_REFRESH };
  try {
    const latest = (await input.readCell(name)).cell;
    if (latest.cellId !== cell.cellId || latest.revision !== cell.revision) return { reason: START_REFRESH };
  } catch {
    return { reason: START_REFRESH };
  }
  return { options: { ...options, cwd: agent.cwd, approve: true } };
}
