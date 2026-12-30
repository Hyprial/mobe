/**
 * Decision record (issue #1502, 2026-12-20; journey #1469 E4, vocabulary 默认 harness / 入口):
 * - `launchBlocker` is the synchronous part of `prepareLaunch`: from the published cell alone it names why 启用 cannot
 *   start (no harness, or several harnesses and no entry), so the panel can say it under the switch before any click.
 *   Reasons that need the member read (model, binding, Pi directory) still come only from `prepareLaunch`.
 * - `harnessChoiceHint` is the contract's 「给 <名> 选一个 harness」 state (no `preferredHarness` on the row, no `kind`
 *   on the entry harness: a fresh main Agent or any Agent after `agent.reset`). It is only said, never blocks the
 *   switch, because a stored model binding can still name the harness at start.
 * - Reason texts use the journey's words (harness, 默认 harness, 「运行」) and never 「入口成员」.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { ConfirmDialogProps } from '../../../../components/primitives';
import type { AgentStartOptions } from '../api/agent-writes';
import {
  MODEL_CONFIGURING_TEXT,
  MODEL_INTENT_CHANGED_TEXT,
  modelReadFailureText,
  type AgentModelConfiguration,
  type AgentModelStatus,
  type HarnessModelPorts,
} from '../api/model-binding';
import { draftFromCell, effectiveEntry, harnessRefs, type CellDocument, type CellDraft } from '../edit/cell-draft';

export interface LaunchIdentity {
  readonly actor: string;
  readonly agentId?: string | null;
  readonly uri?: string;
  readonly cwd?: string | null;
  readonly harness?: string | null;
  readonly lastHarness?: string | null;
  readonly preferredHarness?: string | null;
}

interface LaunchInput {
  readonly expectedModel?: AgentModelConfiguration;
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
export const START_NO_MODEL = '请先在「运行」中给 harness 选好程序和模型，发布后再启用。';
export const START_NO_HARNESS = '还没有 harness，请先选一个 harness';
const NEEDS_MODEL: ReadonlySet<string> = new Set(['claude', 'codex', 'pi']);

export function startNoEntry(harnessCount: number): string {
  return `有 ${harnessCount} 个 harness，请先选默认 harness`;
}

/** 「给 <名> 选一个 harness」 when neither the row nor the entry harness names a harness yet. */
export function harnessChoiceHint(cell: CellDocument, preferredHarness: string | null | undefined, name: string): string | null {
  if (preferredHarness) return null;
  const draft = draftFromCell(cell);
  const entry = effectiveEntry(draft);
  if (!entry) return null;
  const kind = draft.members.find((member) => member.ref === entry)?.data?.kind;
  return typeof kind === 'string' && kind ? null : `给 ${name} 选一个 harness`;
}

/** Why the published cell alone cannot start, or null when only the member read can tell. */
export function launchBlocker(cell: CellDocument): string | null {
  const draft = draftFromCell(cell);
  if (effectiveEntry(draft)) return null;
  const count = harnessRefs(draft).length;
  return count ? startNoEntry(count) : START_NO_HARNESS;
}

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
  if (!member) return { reason: launchBlocker(cell) ?? START_NO_HARNESS };
  const self = member === agent.uri;
  if (member === agent.actor && agent.uri && harnessRefs(draft).includes(agent.uri)) {
    return { reason: '入口 harness 与 Agent 同名，请换用独立的 harness 名再启用。' };
  }
  const data = draft.members.find((m) => m.ref === member)?.data;
  const kind = data?.kind;
  let harness = typeof kind === 'string' && kind ? kind : self
    ? agent.lastHarness ?? agent.harness ?? agent.preferredHarness : null;
  let expectedBindingHarness: string | null = null;
  let initialBindingRevision: number | null = null;
  let initialBindingModel: string | null = null;
  let initialOperation: AgentModelStatus['operation'] = null;
  let initialCleanupPending = false;
  if (!readMember) return { reason: '未能读取成员的运行设置，请刷新后再启用。' };
  try {
    const status = await readMember({ name, member });
    if (!active() || status.member !== member || (agent.agentId && status.agentId !== agent.agentId)
        || status.cell.revision !== cell.revision) return { reason: START_REFRESH };
    if (status.operation?.phase === 'prepared' || status.cleanupPending) return { reason: MODEL_CONFIGURING_TEXT };
    const expected = input.expectedModel;
    const bound = status.binding?.configuration;
    expectedBindingHarness = bound?.harness ?? null;
    initialBindingRevision = status.binding?.bindingRevision ?? null;
    initialBindingModel = bound?.model ?? null;
    initialOperation = status.operation;
    initialCleanupPending = status.cleanupPending;
    if (expected && (bound?.harness !== expected.harness || bound.model !== expected.model.trim())) return { reason: START_REFRESH };
    if (status.binding === null && data?.model) return { reason: MODEL_INTENT_CHANGED_TEXT };
    if (status.binding) {
      if (status.cell.intentMatches !== true) return { reason: MODEL_INTENT_CHANGED_TEXT };
      ({ harness } = status.binding.configuration);
    } else if (harness && NEEDS_MODEL.has(harness)) {
      return { reason: START_NO_MODEL };
    }
  } catch (error) {
    return { reason: modelReadFailureText(error) };
  }
  if (!harness) return { reason: START_NO_MODEL };
  const options = { ...(self ? {} : { member }), harness };
  if (harness !== 'pi') return { options };
  if (!agent.cwd) return { reason: '未能读取 Pi 工作目录，请刷新后再启用。' };
  if (!active() || !await input.approve(self ? agent.actor : member, agent.cwd)) return { reason: '未授权 Pi 工作目录，本次没有启动。' };
  if (!active() || !input.readCell) return { reason: START_REFRESH };
  try {
    const latestMember = await readMember({ name, member });
    if (!active() || latestMember.member !== member || (agent.agentId && latestMember.agentId !== agent.agentId)
        || latestMember.cell.revision !== cell.revision
        || latestMember.cleanupPending !== initialCleanupPending
        || latestMember.binding?.bindingRevision !== initialBindingRevision
        || (latestMember.binding?.configuration.model ?? null) !== initialBindingModel
        || (latestMember.operation?.operationId ?? null) !== (initialOperation?.operationId ?? null)
        || (latestMember.operation?.phase ?? null) !== (initialOperation?.phase ?? null)
        || (latestMember.operation?.expectedBindingRevision ?? null) !== (initialOperation?.expectedBindingRevision ?? null)
        || (latestMember.operation?.expectedCellRevision ?? null) !== (initialOperation?.expectedCellRevision ?? null)
        || (latestMember.operation?.resultBindingRevision ?? null) !== (initialOperation?.resultBindingRevision ?? null)
        || (expectedBindingHarness !== null
          ? latestMember.binding?.configuration.harness !== expectedBindingHarness
          : latestMember.binding !== null && latestMember.binding.configuration.harness !== harness)) return { reason: START_REFRESH };
    const latest = (await input.readCell(name)).cell;
    if (latest.cellId !== cell.cellId || latest.revision !== cell.revision) return { reason: START_REFRESH };
  } catch {
    return { reason: START_REFRESH };
  }
  return { options: { ...options, cwd: agent.cwd, approve: true } };
}
