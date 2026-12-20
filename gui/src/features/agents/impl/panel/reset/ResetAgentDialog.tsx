/**
 * Decision record (issue #1502, 2026-12-20; journey #1469 E5b, t1rd ruling: 重置 on every Agent):
 * - 「重置 <名>」 mirrors the delete dialog on F's `ConfirmDialog`: opening reads `agent.reset.preview`, and the confirm
 *   sends only its `operationId` to `agent.reset`. The body lists the preview's `clears` (会清除) and `keeps` (会保留)
 *   in the journey's words, and says the Agent is stopped first when the preview reports it running.
 * - Local expiry, `PREVIEW_EXPIRED` and `PREVIEW_STALE` read the preview again and ask for a second confirmation. An
 *   unknown outcome or a settlement the daemon did not confirm keeps the confirm disabled with the declared reason, so
 *   a reset is never sent twice.
 * - Tone is default, not danger: reset keeps the Agent, its address and its history.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { AgentResetPreviewResult } from '../../../../../client/generated/types';
import { ConfirmDialog } from '../../../../../components/primitives';
import { RESET_DECLARED_ERROR_TEXT, methodFailureMessage, toAgentRequestError } from '../../api/agent-writes';

export interface ResetAgentDialogProps {
  readonly name: string;
  readonly load: () => Promise<AgentResetPreviewResult>;
  readonly confirm: (operationId: string) => Promise<unknown>;
  readonly onReset: () => void;
  readonly onCancel: () => void;
  readonly now?: () => number;
}

export const RESET_DESCRIPTION = '重置会清除这个 Agent 的运行配置，之后像新建时一样重新选 harness。';
const RESET_RUNNING_TEXT = '它正在运行，重置会先停止它。';
const PREVIEW_EXPIRED_TEXT = '预览已过期，已重新列出会清除和保留的内容，请再确认一次。';
const PREVIEW_STALE_TEXT = 'Agent 已发生变化，已重新列出会清除和保留的内容，请再确认一次。';

const RESET_REQUIRES_READBACK = new Set([
  'LIFECYCLE_OPERATION_UNSETTLED',
  'SUBMIT_OUTCOME_UNKNOWN',
  'DOMAIN_COMMAND_TIMEOUT',
  'OPERATION_IN_PROGRESS',
]);

const CLEARS_LABEL: Readonly<Record<string, string>> = {
  harness: 'harness',
  model: '模型',
  modelBindings: '模型绑定',
  cwd: '工作目录',
  harnessArgs: '启动参数',
  launchSpecs: '启动设置',
  preferredHarness: '默认 harness',
  provider: '服务商偏好',
  lastHarness: '上次使用的 harness',
};

const KEEPS_LABEL: Readonly<Record<string, string>> = {
  displayName: '名字',
  avatar: '头像',
  address: '地址',
  conversations: '对话历史',
  memory: '记忆',
  groups: '群成员身份',
  main: '主 Agent 身份',
};

function labels(items: readonly string[], table: Readonly<Record<string, string>>): readonly string[] {
  return [...new Set(items.map((item) => table[item] ?? item))];
}

export function ResetAgentDialog({ name, load, confirm, onReset, onCancel, now = Date.now }: ResetAgentDialogProps) {
  const [preview, setPreview] = useState<AgentResetPreviewResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [settled, setSettled] = useState(false);
  const locked = useRef(false);
  const pending = useRef<symbol | null>(null);
  const previewSeq = useRef(0);

  const reload = useCallback(async (next: string | null) => {
    const seq = ++previewSeq.current;
    setPreview(null);
    setError(null);
    setNotice(next);
    try {
      const result = await load();
      if (seq === previewSeq.current) setPreview(result);
    } catch (failure) {
      if (seq === previewSeq.current) setError(methodFailureMessage(RESET_DECLARED_ERROR_TEXT, toAgentRequestError(failure)).text);
    }
  }, [load]);

  useEffect(() => {
    setBusy(false);
    void reload(null);
    return () => {
      previewSeq.current += 1;
      pending.current = null;
    };
  }, [reload]);

  async function execute() {
    if (pending.current !== null || locked.current || (!preview && error === null)) return;
    const attempt = Symbol();
    pending.current = attempt;
    setBusy(true);
    try {
      if (!preview || now() >= preview.expiresAt) {
        await reload(preview ? PREVIEW_EXPIRED_TEXT : null);
        return;
      }
      await confirm(preview.operationId);
      if (pending.current !== attempt) return;
      locked.current = true;
      setSettled(true);
      onReset();
    } catch (failure) {
      if (pending.current !== attempt) return;
      const request = toAgentRequestError(failure);
      if (request.code === 'PREVIEW_EXPIRED' || request.code === 'PREVIEW_STALE') {
        await reload(request.code === 'PREVIEW_EXPIRED' ? PREVIEW_EXPIRED_TEXT : PREVIEW_STALE_TEXT);
        return;
      }
      const message = methodFailureMessage(RESET_DECLARED_ERROR_TEXT, request);
      if (message.dispatch === 'unknown' || RESET_REQUIRES_READBACK.has(request.code)) {
        locked.current = true;
        setSettled(true);
      }
      setError(message.text);
    } finally {
      if (pending.current === attempt) {
        pending.current = null;
        setBusy(false);
      }
    }
  }

  const retryPreview = !preview && error !== null && !settled;
  return (
    <ConfirmDialog
      open
      title={`重置 ${name}`}
      confirmLabel={retryPreview ? '重新预览' : '重置'}
      busy={busy}
      confirmDisabled={settled || (!preview && !retryPreview)}
      onConfirm={() => void execute()}
      onCancel={() => { if (pending.current === null) onCancel(); }}
      body={(
        <div className="agent-panel__destroy">
          <p>{RESET_DESCRIPTION}</p>
          {!preview && !error ? <p role="status">正在列出会清除和保留的内容…</p> : null}
          {notice && preview ? <p role="status">{notice}</p> : null}
          {preview?.running ? <p>{RESET_RUNNING_TEXT}</p> : null}
          {preview ? (
            <div className="agent-panel__reset-lists">
              <section>
                <h3 className="agent-panel__reset-title">会清除</h3>
                <ul aria-label="会清除">
                  {labels(preview.clears, CLEARS_LABEL).map((label) => <li key={label}>{label}</li>)}
                </ul>
              </section>
              <section>
                <h3 className="agent-panel__reset-title">会保留</h3>
                <ul aria-label="会保留">
                  {labels(preview.keeps, KEEPS_LABEL).map((label) => <li key={label}>{label}</li>)}
                </ul>
              </section>
            </div>
          ) : null}
          {error ? <p role="alert">{error}</p> : null}
        </div>
      )}
    />
  );
}
