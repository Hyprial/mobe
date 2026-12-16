import type { AgentCellGetResult } from '../../../../../client/generated/types';
import {
  MODEL_CONFIGURING_TEXT,
  MODEL_CONFLICT_TEXT,
  modelBindingFailureOf,
  modelBindingStatusText,
  modelConfigureRequest,
  modelReadFailureText,
  newModelOperationId,
  usableModelCellRevision,
  type AgentModelConfiguration,
  type AgentModelConfigureRequest,
  type AgentModelStatus,
  type HarnessModelPorts,
} from '../../api/model-binding';
import { sameValue, type CellDocument } from '../cell-draft';

export type ModelEdits = Readonly<Partial<Record<string, AgentModelConfiguration>>>;

type ReadCell = (name: string) => Promise<AgentCellGetResult>;

export interface ModelPublication {
  readonly cell: CellDocument;
  readonly edits: ModelEdits;
  readonly problem?: { readonly member: string; readonly text: string; readonly conflict?: boolean; readonly readOnly?: boolean; readonly status?: AgentModelStatus };
  readonly pending?: AgentModelConfigureRequest;
}

export const MODEL_ID_REQUIRED = '请填写模型 ID。';
export const MODEL_CELL_UNAVAILABLE = 'Cell 尚未就绪';
export const MODEL_READBACK_REQUIRED = '模型设置结果未确认，请刷新核对。';

export function modelReceiptConfirmed(status: AgentModelStatus, request: AgentModelConfigureRequest): boolean {
  const { binding, operation, cell } = status;
  if (status.cleanupPending || status.member !== request.member || operation?.operationId !== request.operationId || operation.phase !== 'finalized'
      || binding === null || operation.resultBindingRevision !== binding.bindingRevision
      || binding.bindingRevision <= request.expectedBindingRevision || cell.intentMatches !== true || !usableModelCellRevision(cell.revision)) return false;
  const { configuration } = binding;
  const sent = request.configuration;
  return configuration.schemaVersion === 2 && configuration.harness === sent.harness
    && configuration.mode === sent.mode && configuration.model === sent.model;
}

export async function configurePendingModel(
  request: AgentModelConfigureRequest,
  cell: CellDocument,
  edits: ModelEdits,
  configure: NonNullable<HarnessModelPorts['configureMember']>,
  readCell: ReadCell,
  active: () => boolean,
  clearRefused: (request: AgentModelConfigureRequest) => void,
  readMember?: HarnessModelPorts['readMember'],
): Promise<ModelPublication> {
  const { name, member } = request;
  const uncertain = { cell, edits, pending: request, problem: { member, text: MODEL_READBACK_REQUIRED } };
  let receipt: AgentModelStatus;
  try {
    receipt = await configure(request);
  } catch (error) {
    const failure = modelBindingFailureOf(error);
    if (failure.kind === 'failed' && failure.sameOperation) return uncertain;
    clearRefused(request);
    return { cell, edits, problem: {
      member, text: modelBindingStatusText(failure), conflict: failure.kind === 'conflict',
      readOnly: failure.kind === 'failed' && failure.code === 'USER_AGENT_IMMUTABLE',
    } };
  }
  if (!active() || !modelReceiptConfirmed(receipt, request)) return uncertain;
  try {
    const got = await readCell(name);
    if (!active() || got.cell.cellId !== cell.cellId) return uncertain;
    if (got.cell.revision !== receipt.cell.revision) {
      if (!readMember || receipt.cell.revision === null || got.cell.revision < receipt.cell.revision
          || got.cell.params['cell.entry'] !== cell.params['cell.entry']
          || !sameValue(got.cell.members, cell.members)) return uncertain;
      const status = await readMember({ name, member, operationId: request.operationId });
      if (!active() || status.agentId !== receipt.agentId || status.cell.revision !== got.cell.revision
          || status.binding?.bindingRef !== receipt.binding?.bindingRef
          || status.binding?.bindingRevision !== receipt.binding?.bindingRevision
          || !modelReceiptConfirmed(status, request)) return uncertain;
    }
    const remaining = { ...edits };
    delete remaining[member];
    return { cell: got.cell, edits: remaining };
  } catch {
    return uncertain;
  }
}

export async function publishModelEdits(
  name: string,
  base: CellDocument,
  edits: ModelEdits,
  ports: HarnessModelPorts | undefined,
  readCell: ReadCell | undefined,
  active: () => boolean,
  track: (cell: CellDocument, edits: ModelEdits, request?: AgentModelConfigureRequest) => void,
  clearRefused: (request: AgentModelConfigureRequest) => void,
): Promise<ModelPublication> {
  let remaining = edits;
  let cell = base;
  const { readMember, configureMember } = ports ?? {};
  for (const [member, selection] of Object.entries(edits)) {
    if (!selection || !active()) continue;
    if (!readMember || !configureMember || !readCell) {
      return { cell, edits: remaining, problem: { member, text: '本次会话无法提交模型设置。' } };
    }
    let request: AgentModelConfigureRequest | null;
    try {
      const status = await readMember({ name, member });
      if (!active()) break;
      if (!usableModelCellRevision(status.cell.revision)) {
        return { cell, edits: remaining, problem: { member, text: MODEL_CELL_UNAVAILABLE, status } };
      }
      if (status.member !== member || status.cell.revision !== cell.revision) {
        return { cell, edits: remaining, problem: { member, text: MODEL_CONFLICT_TEXT, conflict: true } };
      }
      if (status.operation?.phase === 'prepared' || status.cleanupPending) {
        return { cell, edits: remaining, problem: { member, text: MODEL_CONFIGURING_TEXT, status } };
      }
      request = modelConfigureRequest(name, member, newModelOperationId(), status, selection);
    } catch (error) {
      return { cell, edits: remaining, problem: { member, text: modelReadFailureText(error) } };
    }
    if (request === null) return { cell, edits: remaining, problem: { member, text: MODEL_ID_REQUIRED } };
    track(cell, remaining, request);
    const result = await configurePendingModel(request, cell, remaining, configureMember, readCell, active, clearRefused, readMember);
    if (result.problem) return result;
    cell = result.cell;
    remaining = result.edits;
    track(cell, remaining);
  }
  return { cell, edits: remaining };
}
