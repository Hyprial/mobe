import type { AgentCellGetResult } from '../../../../../client/generated/types';
import {
  MODEL_CONFIGURING_TEXT,
  MODEL_CONFLICT_TEXT,
  modelBindingFailureOf,
  modelBindingStatusText,
  modelConfigureRequest,
  newModelOperationId,
  usableModelCellRevision,
  type AgentModelConfiguration,
  type AgentModelConfigureRequest,
  type AgentModelStatus,
  type HarnessModelPorts,
} from '../../api/model-binding';
import type { CellDocument } from '../cell-draft';

export type ModelEdits = Readonly<Partial<Record<string, AgentModelConfiguration>>>;

type ReadCell = (name: string) => Promise<AgentCellGetResult>;

export interface ModelPublication {
  readonly cell: CellDocument;
  readonly edits: ModelEdits;
  readonly problem?: { readonly member: string; readonly text: string; readonly conflict?: boolean; readonly status?: AgentModelStatus };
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

function failure(cell: CellDocument, edits: ModelEdits, member: string, error: unknown): ModelPublication {
  const state = modelBindingFailureOf(error);
  return { cell, edits, problem: { member, text: modelBindingStatusText(state), conflict: state.kind === 'conflict' } };
}

export async function publishModelEdits(
  name: string,
  base: CellDocument,
  edits: ModelEdits,
  ports: HarnessModelPorts | undefined,
  readCell: ReadCell | undefined,
  active: () => boolean,
  track: (cell: CellDocument, edits: ModelEdits, request?: AgentModelConfigureRequest) => void,
): Promise<ModelPublication> {
  const remaining = { ...edits };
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
      return failure(cell, remaining, member, error);
    }
    if (request === null) return { cell, edits: remaining, problem: { member, text: MODEL_READBACK_REQUIRED } };
    track(cell, { ...remaining }, request);
    let receipt: AgentModelStatus;
    try {
      receipt = await configureMember(request);
    } catch (error) {
      const state = modelBindingFailureOf(error);
      const refused = failure(cell, remaining, member, error);
      return state.kind === 'failed' && state.sameOperation ? { ...refused, pending: request } : refused;
    }
    if (!active() || !modelReceiptConfirmed(receipt, request)) {
      return { cell, edits: remaining, pending: request, problem: { member, text: MODEL_READBACK_REQUIRED } };
    }
    try {
      const got = await readCell(name);
      if (!active() || got.cell.revision !== receipt.cell.revision) {
        return { cell, edits: remaining, pending: request, problem: { member, text: MODEL_READBACK_REQUIRED } };
      }
      cell = got.cell;
      delete remaining[member];
      track(cell, { ...remaining });
    } catch {
      return { cell, edits: remaining, pending: request, problem: { member, text: MODEL_READBACK_REQUIRED } };
    }
  }
  return { cell, edits: remaining };
}
