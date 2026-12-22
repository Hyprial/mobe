/**
 * Decision record (issue #1502, 2026-12-20; journey #1469 E5b, t1rd ruling: 重置 on every Agent):
 * - 「重置 <名>」 mirrors the delete dialog on F's `ConfirmDialog`: opening reads `agent.reset.preview`, and the confirm
 *   sends only its `operationId` to `agent.reset`. The body lists the preview's `clears` (会清除) and `keeps` (会保留)
 *   in the journey's words, and says the Agent is stopped first when the preview reports it running.
 * - Local expiry, `PREVIEW_EXPIRED` and `PREVIEW_STALE` read the preview again and ask for a second confirmation. An
 *   unknown outcome or a settlement the daemon did not confirm keeps the confirm disabled with the declared reason, so
 *   a reset is never sent twice.
 * - Tone is default, not danger: reset keeps the Agent, its address and its history.
 * Decision record (lead review, 2026-12-21; journey #1469 E5b):
 * - 会清除 shows plain items in the order the preview lists them: harness, 模型, 工作目录, 启动参数. Every preview field
 *   folds into one item (`CLEARS_GROUP`); a field the GUI does not know is left out, never shown by its wire name.
 *   Field-level detail stays in the preview's JSON for CLI and `--json` readers.
 * - A custom tool rule is its own item (t1rd, 2026-12-21). The daemon puts a custom `deny` first, so a loosened
 *   permission is seen first, and a sentence says the default rules apply after a harness is chosen again. The main
 *   Agent has no default deny rules (#1652), so its sentence never mentions defaults. Extra harness members are named from
 *   `removedMembers`.
 * - 会保留 shows 名字、头像、地址、记忆、对话历史、所在的群, and 平台接入 when the preview lists `adapters` (only an
 *   Agent with a connected platform, 2026-12-21); 「主 Agent 标记」 is added only when the preview says the
 *   Agent is the main one.
 * - The stop sentence follows the panel's confirmed state: 「它正在运行，重置会先停止它。」 only when the panel and
 *   the preview both say it is running; 「如果它正在运行，重置会先停止它。」 when the state is unknown or disagrees with the preview; nothing
 *   when both say it is stopped.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { AgentResetPreviewResult } from '../../../../../client/generated/types';
import { ConfirmDialog } from '../../../../../components/primitives';
import { RESET_DECLARED_ERROR_TEXT, methodFailureMessage, toAgentRequestError } from '../../api/agent-writes';

export interface ResetAgentDialogProps {
  readonly name: string;
  readonly running: boolean | null;
  readonly load: () => Promise<AgentResetPreviewResult>;
  readonly confirm: (operationId: string) => Promise<unknown>;
  readonly onReset: () => void;
  readonly onCancel: () => void;
  readonly now?: () => number;
}

export const RESET_DESCRIPTION = '重置会清除这个 Agent 的运行配置，之后像新建时一样重新选 harness。';
const RESET_RUNNING_TEXT = '它正在运行，重置会先停止它。';
const RESET_MAYBE_RUNNING_TEXT = '如果它正在运行，重置会先停止它。';
const PREVIEW_EXPIRED_TEXT = '预览已过期，已重新列出会清除和保留的内容，请再确认一次。';
const PREVIEW_STALE_WARNING = 'Agent 已发生变化，重置没有完成，它可能已经停止运行。';
const PREVIEW_STALE_TEXT = `${PREVIEW_STALE_WARNING}已重新列出会清除和保留的内容，请再确认一次。`;

const RESET_REQUIRES_READBACK = new Set([
  'LIFECYCLE_OPERATION_UNSETTLED',
  'SUBMIT_OUTCOME_UNKNOWN',
  'DOMAIN_COMMAND_TIMEOUT',
  'OPERATION_IN_PROGRESS',
]);


const CLEARS_GROUP: Readonly<Record<string, string>> = {
  customDeny: '自定义工具权限规则（禁止）',
  customAllow: '自定义工具权限规则（允许）',
  harness: 'harness',
  preferredHarness: 'harness',
  lastHarness: 'harness',
  lastSessionId: 'harness',
  runtimeCapabilities: 'harness',
  model: '模型',
  modelBindings: '模型',
  provider: '模型',
  cwd: '工作目录',
  harnessArgs: '启动参数',
  launchSpecs: '启动参数',
};

const KEEPS_ORDER: readonly (readonly [string, string])[] = [
  ['displayName', '名字'],
  ['avatar', '头像'],
  ['address', '地址'],
  ['memory', '记忆'],
  ['conversations', '对话历史'],
  ['groups', '所在的群'],
  ['adapters', '平台接入'],
];

export function clearsLabels(clears: readonly string[], removedMembers: readonly string[]): readonly string[] {
  const groups = [...new Set(clears.flatMap((field) => CLEARS_GROUP[field] ?? []))];
  return removedMembers.length > 0 ? [...groups, `附加 harness 成员：${removedMembers.join('、')}`] : groups;
}

function customRulesText(clears: readonly string[], main: boolean): string | null {
  if (!clears.includes('customDeny') && !clears.includes('customAllow')) return null;
  if (!main) return '重新选 harness 后使用默认的工具权限规则，自定义规则需要重新设置。';
  return clears.includes('customDeny')
    ? '重置后主 Agent 没有任何禁止规则，自定义规则需要重新设置。'
    : '重新选 harness 后，自定义规则需要重新设置。';
}

export function keepsLabels(keeps: readonly string[], main: boolean): readonly string[] {
  const listed = KEEPS_ORDER.filter(([field]) => keeps.includes(field)).map(([, label]) => label);
  return main ? [...listed, '主 Agent 标记'] : listed;
}

function stopText(running: boolean | null, previewRunning: boolean): string | null {
  if (running === true && previewRunning) return RESET_RUNNING_TEXT;
  if (running === false && !previewRunning) return null;
  return RESET_MAYBE_RUNNING_TEXT;
}

export function ResetAgentDialog({ name, running, load, confirm, onReset, onCancel, now = Date.now }: ResetAgentDialogProps) {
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
        await reload(preview ? PREVIEW_EXPIRED_TEXT : notice);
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

  const rulesText = preview ? customRulesText(preview.clears, preview.main) : null;
  const previewNotice = preview ? notice : notice === PREVIEW_STALE_TEXT ? PREVIEW_STALE_WARNING : null;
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
          {previewNotice ? <p role="status">{previewNotice}</p> : null}
          {preview && stopText(running, preview.running) ? <p>{stopText(running, preview.running)}</p> : null}
          {preview ? (
            <div className="agent-panel__reset-lists">
              <section>
                <h3 className="agent-panel__reset-title">会清除</h3>
                <ul aria-label="会清除">
                  {clearsLabels(preview.clears, preview.removedMembers).map((label) => <li key={label}>{label}</li>)}
                </ul>
                {rulesText ? <p>{rulesText}</p> : null}
              </section>
              <section>
                <h3 className="agent-panel__reset-title">会保留</h3>
                <ul aria-label="会保留">
                  {keepsLabels(preview.keeps, preview.main).map((label) => <li key={label}>{label}</li>)}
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
