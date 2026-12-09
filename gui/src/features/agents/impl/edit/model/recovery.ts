import { usableModelCellRevision, type AgentModelConfigureRequest, type AgentModelStatus } from '../../api/model-binding';
import { MODEL_CELL_UNAVAILABLE, modelReceiptConfirmed } from './publication';

export const MODEL_RECOVERY_CONFLICT = '核对模型设置时发现修订已变化。请刷新后重新确认草稿。';

type Recovery =
  | { readonly kind: 'retry' | 'blocked' | 'conflict'; readonly message: string }
  | { readonly kind: 'settled'; readonly confirmed: boolean };

export function modelRecovery(status: AgentModelStatus, request: AgentModelConfigureRequest): Recovery {
  const { operation, binding, member, cell, cleanupPending } = status;
  if (member !== request.member || cleanupPending || (operation && operation.operationId !== request.operationId)) {
    return { kind: 'blocked', message: '当前状态无法核对原模型请求，请刷新后再试。' };
  }
  if (operation && operation.phase !== 'prepared') return { kind: 'settled', confirmed: modelReceiptConfirmed(status, request) };
  if (operation?.phase === 'prepared') {
    if (operation.expectedBindingRevision !== request.expectedBindingRevision || operation.expectedCellRevision !== request.expectedCellRevision) {
      return { kind: 'blocked', message: '原请求的预期修订无法核对，请刷新后再试。' };
    }
    return { kind: 'retry', message: '原请求已准备，尚未完成。放弃不会取消 daemon 上的操作。' };
  }
  if (!usableModelCellRevision(cell.revision)) return { kind: 'blocked', message: MODEL_CELL_UNAVAILABLE };
  if (cell.revision !== request.expectedCellRevision || (binding?.bindingRevision ?? 0) !== request.expectedBindingRevision) {
    return { kind: 'conflict', message: MODEL_RECOVERY_CONFLICT };
  }
  return { kind: 'retry', message: '未查到原请求，可以用同一请求重试。' };
}
