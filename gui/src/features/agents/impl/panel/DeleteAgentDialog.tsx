/**
 * Decision record (GUI rework P2 layer 5, 2026-12-09; P2-plan §1.8, §3.1):
 * - Moved from `destroy/AgentDeleteDialog.tsx` onto F's `ConfirmDialog` (tone danger). The panel and the edit page use
 *   the same dialog; each decides what happens after a deletion through `onDeleted`.
 * - Opening reads `agent.destroy.preview`; the rows come from it: 工作目录, 平台绑定 「解除 N 个」, 定时任务, 待投递消息, and
 *   模型绑定清理 only when the preview carries `modelBindingCleanup`. The prototype's 「对话记录 保留」 row has no preview
 *   field, so the description says it instead.
 * - `ConfirmDialog` has two buttons. When the preview failed, the confirm button reads 「重新预览」 and reads it again.
 *   A preview past `expiresAt`, or a `PREVIEW_EXPIRED` answer, is read again and the dialog asks for a second
 *   confirmation; nothing is deleted on the stale operation.
 * - An unknown destroy outcome is not resent: the confirm button stays disabled and the text says the result is
 *   unknown. Every other failure shows the declared text and leaves the dialog open.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { AgentDestroyPreviewResult } from '../../../../client/generated/types';
import { ConfirmDialog } from '../../../../components/primitives';
import { DESTROY_DECLARED_ERROR_TEXT, methodFailureMessage, toAgentRequestError } from '../api/agent-writes';

export interface DeleteAgentDialogProps {
  readonly name: string;
  readonly load: () => Promise<AgentDestroyPreviewResult>;
  readonly confirm: (operationId: string) => Promise<unknown>;
  readonly onDeleted: () => void;
  readonly onCancel: () => void;
  readonly now?: () => number;
}

export const DELETE_DESCRIPTION = '删除前会先列出受影响的内容；对话记录留在 OrgFS 里。';
export const PREVIEW_EXPIRED_TEXT = '预览已过期，已重新列出受影响的内容，请再确认一次。';

/** The rows a destroy preview lists, in the prototype's order. */
export function destroyRows(preview: AgentDestroyPreviewResult): readonly { readonly label: string; readonly value: string }[] {
  const bindings = preview.adapterBindings.length;
  const cleanup = preview.modelBindingCleanup;
  return [
    { label: '工作目录', value: preview.workspace.path },
    { label: '平台绑定', value: bindings > 0 ? `解除 ${bindings} 个` : '无' },
    { label: '定时任务', value: preview.routines.length > 0 ? preview.routines.join('、') : '无' },
    { label: '待投递消息', value: `${preview.pendingMessages} 条` },
    ...(cleanup ? [{ label: '模型绑定清理', value: `${cleanup.bindings} 个绑定 · ${cleanup.operations} 个操作` }] : []),
  ];
}

export function DeleteAgentDialog({ name, load, confirm, onDeleted, onCancel, now = Date.now }: DeleteAgentDialogProps) {
  const [preview, setPreview] = useState<AgentDestroyPreviewResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [settled, setSettled] = useState(false);
  const active = useRef(true);

  const reload = useCallback(async (expired: boolean) => {
    setPreview(null);
    setError(null);
    setNotice(expired ? PREVIEW_EXPIRED_TEXT : null);
    try {
      const next = await load();
      if (active.current) setPreview(next);
    } catch (failure) {
      if (active.current) setError(methodFailureMessage(DESTROY_DECLARED_ERROR_TEXT, toAgentRequestError(failure)).text);
    }
  }, [load]);

  useEffect(() => {
    active.current = true;
    void reload(false);
    return () => { active.current = false; };
  }, [reload]);

  async function execute() {
    if (!preview) {
      if (error && !settled) await reload(false);
      return;
    }
    if (busy || settled) return;
    if (now() >= preview.expiresAt) {
      await reload(true);
      return;
    }
    setBusy(true);
    try {
      await confirm(preview.operationId);
      if (active.current) onDeleted();
    } catch (failure) {
      const request = toAgentRequestError(failure);
      if (!active.current) return;
      if (request.code === 'PREVIEW_EXPIRED') {
        await reload(true);
        return;
      }
      const message = methodFailureMessage(DESTROY_DECLARED_ERROR_TEXT, request);
      if (message.dispatch === 'unknown') setSettled(true);
      setError(message.text);
    } finally {
      if (active.current) setBusy(false);
    }
  }

  const retryPreview = !preview && error !== null && !settled;
  return (
    <ConfirmDialog
      open
      tone="danger"
      title={`删除 ${name}`}
      confirmLabel={retryPreview ? '重新预览' : '删除 Agent'}
      busy={busy}
      confirmDisabled={settled || (!preview && !retryPreview)}
      onConfirm={() => void execute()}
      onCancel={() => { if (!busy) onCancel(); }}
      body={(
        <div className="agent-panel__destroy">
          <p>{DELETE_DESCRIPTION}</p>
          {!preview && !error ? <p role="status">正在列出受影响的内容…</p> : null}
          {notice && preview ? <p role="status">{notice}</p> : null}
          {preview ? (
            <dl className="agent-panel__facts">
              {destroyRows(preview).map((row) => (
                <div key={row.label}><dt>{row.label}</dt><dd>{row.value}</dd></div>
              ))}
            </dl>
          ) : null}
          {error ? <p role="alert">{error}</p> : null}
        </div>
      )}
    />
  );
}
