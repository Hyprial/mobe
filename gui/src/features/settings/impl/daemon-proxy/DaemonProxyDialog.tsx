/**
 * Decision record (ppx-v2 shared daemon proxy dialog, 2026-12-12; ppx-n6-gui wiring):
 * - Single shared proxy editor opened from the current Device page and pre-login page.
 * - SET AND TEST ONLY: Auto/Off/Custom segmented control, conditional address, exclusions,
 *   Test disclosure (public destination, direct vs proxy comparison, no retry) via shared Notice,
 *   and Save/Reset/Test via shared Dialog/Button primitives.
 * - The daemon owns proxy grammar, normalization and caps. The UI checks only Custom completeness
 *   and immediately clears and rejects credential-bearing input/paste (`@`).
 * - Accepts an optional DaemonProxyApi built outside the view; unread/read-only falls back to useNotifyUnavailable.
 * - N7: adds pre-click Cloudflare trace disclosure, inline testing progress, and ephemeral bound result legs.
 */
import {
  useEffect,
  useId,
  useRef,
  type ClipboardEvent,
  type FormEvent,
  type KeyboardEvent,
} from 'react';
import { Button, Dialog, Field, Notice, type UiTone } from '../../../../components/primitives';
import type { DaemonProxyApi, DaemonProxyTestLeg, DaemonProxyTestLegStatus, DaemonProxyTestResult } from '../api/daemon-proxy-api';
import { MODE_OPTIONS, useDaemonProxyController } from './use-daemon-proxy-controller';

export interface DaemonProxyDialogProps {
  readonly open: boolean;
  readonly onClose: () => void;
  readonly api?: DaemonProxyApi;
}

const LEG_STATUS_LABELS: Readonly<Record<DaemonProxyTestLegStatus, string>> = {
  ok: '成功', timeout: '超时', tls_error: 'TLS 错误', http_error: 'HTTP 错误', invalid_response: '响应异常', network_error: '网络错误',
};

function describeVerdict(r: DaemonProxyTestResult): { readonly tone: UiTone; readonly title: string; readonly summary: string } {
  if (r.verdict === 'direct') return { tone: 'positive', title: '直连探测成功', summary: '当前已保存设置走直连，仅反映公开目标探测结果。' };
  if (r.verdict === 'working') {
    return r.direct.status === 'ok'
      ? { tone: 'positive', title: '代理链路正常', summary: '已确认经代理连通公开目标，仅反映本次探测。' }
      : { tone: 'positive', title: '代理链路正常（直连对照失败）', summary: '已确认经代理连通公开目标，但直连对照失败。' };
  }
  if (r.verdict === 'same_exit') return { tone: 'info', title: '代理已生效（与直连同出口）', summary: '已确认走代理，与直连出口一致，同出口不等于绕过。' };
  if (r.verdict === 'bypassed') return { tone: 'warning', title: '代理被绕过', summary: '请求虽连通但未走代理，请检查代理与排除设置。' };
  if (r.route === 'proxy') {
    return r.direct.status === 'ok'
      ? { tone: 'danger', title: '代理探测失败', summary: '代理未连通且不会回退直连，直连成功不代表代理正常。' }
      : { tone: 'danger', title: '代理探测失败', summary: '代理与直连均未连通，未自动重试。' };
  }
  return { tone: 'danger', title: '直连探测失败', summary: '直连未连通公开目标，未自动重试。' };
}

function legRowsFor(r: DaemonProxyTestResult): readonly {
  readonly id: 'through' | 'direct'; readonly label: string; readonly leg: DaemonProxyTestLeg;
  readonly proxyText: string; readonly badgeTone: 'ok' | 'warn' | 'fail';
}[] {
  const directBadge = r.direct.status === 'ok' ? 'ok' : 'fail';
  if (r.route === 'proxy' && r.through) {
    const throughBadge = r.through.status !== 'ok' ? 'fail' : r.through.usedProxy ? 'ok' : 'warn';
    return [
      { id: 'through', label: '代理路径', leg: r.through, proxyText: r.through.usedProxy ? '已走代理' : '未走代理', badgeTone: throughBadge },
      { id: 'direct', label: '直连对照', leg: r.direct, proxyText: '直连', badgeTone: directBadge },
    ];
  }
  return [{ id: 'direct', label: '直连探测', leg: r.direct, proxyText: '直连', badgeTone: directBadge }];
}

export function DaemonProxyDialog({ open, onClose, api }: DaemonProxyDialogProps) {
  const modeLabelId = useId();
  const endpointId = useId();
  const exclusionsId = useId();
  const formRef = useRef<HTMLFormElement>(null);
  const groupRef = useRef<HTMLDivElement>(null);
  const testOutputRef = useRef<HTMLDivElement>(null);

  const {
    statusSummary, savedRevision, mode, modeHint: activeHint, endpoint, noProxyText, endpointError,
    noProxyError, busyKind, feedback, testResult, writeDisabled, testDisabled, selectMode,
    changeEndpoint: handleEndpointChange, rejectCredentialPaste, changeNoProxyText: handleNoProxyChange,
    reload, save, reset: handleReset, testConnection: handleTest,
  } = useDaemonProxyController({ open, api });
  const isBusy = busyKind !== 'idle';
  const verdict = testResult ? describeVerdict(testResult) : null;
  const legRows = testResult ? legRowsFor(testResult) : [];

  useEffect(() => {
    if (busyKind === 'testing' || testResult !== null) {
      testOutputRef.current?.scrollIntoView?.({ block: 'nearest' });
    }
  }, [busyKind, testResult]);

  function handleSegmentKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number): void {
    if (isBusy) return;
    let nextIndex: number | null = null;
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      nextIndex = (index + 1) % MODE_OPTIONS.length;
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
      nextIndex = (index - 1 + MODE_OPTIONS.length) % MODE_OPTIONS.length;
    } else if (event.key === 'Home') {
      nextIndex = 0;
    } else if (event.key === 'End') {
      nextIndex = MODE_OPTIONS.length - 1;
    }
    if (nextIndex === null) return;
    event.preventDefault();
    const option = MODE_OPTIONS[nextIndex]!;
    selectMode(option.id);
    groupRef.current
      ?.querySelector<HTMLButtonElement>(`[data-proxy-mode="${option.id}"]`)
      ?.focus();
  }

  function handleEndpointPaste(event: ClipboardEvent<HTMLInputElement>): void {
    if (rejectCredentialPaste('endpoint', event.clipboardData.getData('text'))) event.preventDefault();
  }

  function handleNoProxyPaste(event: ClipboardEvent<HTMLTextAreaElement>): void {
    if (rejectCredentialPaste('noProxy', event.clipboardData.getData('text'))) event.preventDefault();
  }

  function handleSubmit(event: FormEvent): void {
    event.preventDefault();
    save();
  }

  return (
    <Dialog
      open={open}
      title="网络代理"
      description="配置本机 daemon 代理。"
      onClose={onClose}
      closeOnEscape
      closeOnBackdrop
      className="daemon-proxy-dialog"
      actions={[
        { label: '重置', variant: 'secondary', disabled: writeDisabled, loading: busyKind === 'resetting', onClick: handleReset },
        { label: '测试连接', variant: 'secondary', disabled: testDisabled, loading: busyKind === 'testing', onClick: handleTest },
        {
          label: '保存',
          variant: 'primary',
          disabled: writeDisabled,
          loading: busyKind === 'saving',
          onClick: () => formRef.current?.requestSubmit(),
        },
      ]}
    >
      <form ref={formRef} className="daemon-proxy-form" aria-busy={isBusy} onSubmit={handleSubmit} noValidate>
        <dl className="daemon-proxy-status">
          <dt className="daemon-proxy-status__label">当前设置</dt>
          <dd className="daemon-proxy-status__value">{statusSummary}</dd>
        </dl>

        {feedback ? (
          <Notice
            tone={feedback.tone}
            role={feedback.tone === 'danger' ? 'alert' : 'status'}
            className="daemon-proxy-feedback"
          >
            <div className="daemon-proxy-feedback__row" data-inline-feedback="blocking">
              <span className="daemon-proxy-feedback__message">{feedback.message}</span>
              {feedback.offerReload ? (
                <Button variant="secondary" size="compact" disabled={isBusy} onClick={reload}>
                  重新读取
                </Button>
              ) : null}
            </div>
          </Notice>
        ) : null}

        <div className="daemon-proxy-mode">
          <span id={modeLabelId} className="ui-field__label">
            代理模式
          </span>
          <div
            ref={groupRef}
            role="radiogroup"
            aria-labelledby={modeLabelId}
            className="daemon-proxy-segmented"
          >
            {MODE_OPTIONS.map((option, index) => {
              const checked = mode === option.id;
              const tabIndex = checked || (mode === null && index === 0) ? 0 : -1;
              return (
                <button
                  key={option.id}
                  type="button"
                  role="radio"
                  aria-checked={checked}
                  tabIndex={tabIndex}
                  disabled={isBusy}
                  data-proxy-mode={option.id}
                  className="daemon-proxy-segmented__option"
                  onClick={() => selectMode(option.id)}
                  onKeyDown={(event) => handleSegmentKeyDown(event, index)}
                >
                  {option.label}
                </button>
              );
            })}
          </div>
          <p className="daemon-proxy-mode-hint">{activeHint}</p>
        </div>

        {mode === 'custom' && (
          <Field
            label="代理地址"
            htmlFor={endpointId}
            hint="不含用户名和密码，保存时由 daemon 校验。"
            error={endpointError}
            required
          >
            <input
              id={endpointId}
              className="daemon-proxy-code-field"
              type="text"
              inputMode="url"
              placeholder="http://"
              value={endpoint}
              disabled={isBusy}
              autoComplete="off"
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck={false}
              onPaste={handleEndpointPaste}
              onChange={(event) => handleEndpointChange(event.target.value)}
            />
          </Field>
        )}

        <Field
          label="排除地址"
          htmlFor={exclusionsId}
          hint="按行或逗号分隔，保存时由 daemon 校验。"
          error={noProxyError}
        >
          <textarea
            id={exclusionsId}
            className="daemon-proxy-code-field"
            rows={2}
            placeholder="每行一项，或用逗号分隔"
            value={noProxyText}
            disabled={isBusy}
            autoComplete="off"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            onPaste={handleNoProxyPaste}
            onChange={(event) => handleNoProxyChange(event.target.value)}
          />
        </Field>

        <Notice tone="neutral" className="daemon-proxy-disclosure">
          测试说明：按已保存设置单次探测公开 Cloudflare trace 目标，启用代理时也会发直连对照，不保存草稿，不自动重试。
        </Notice>

        <div ref={testOutputRef} className="daemon-proxy-test-slot">
          {busyKind === 'testing' ? (
            <Notice tone="info" role="status" className="daemon-proxy-test-progress">
              <span data-inline-feedback="progress">{`正在测试已保存设置（修订 #${savedRevision ?? 0}）的连接，不会自动重试…`}</span>
            </Notice>
          ) : testResult && verdict ? (
            <section className="daemon-proxy-test-result" aria-label="连接测试结果" data-inline-feedback="state">
              <Notice tone={verdict.tone} title={verdict.title} role={verdict.tone === 'danger' ? 'alert' : 'status'} className="daemon-proxy-test-verdict">
                <p className="daemon-proxy-test-summary">{verdict.summary}</p>
                <p className="daemon-proxy-test-meta">{`已保存修订 #${testResult.revision}`}</p>
              </Notice>
              <ul className="daemon-proxy-legs">
                {legRows.map((row) => (
                  <li key={row.id} className="daemon-proxy-leg">
                    <div className="daemon-proxy-leg__head">
                      <span className="daemon-proxy-leg__label">{row.label}</span>
                      <span className={`daemon-proxy-leg__status daemon-proxy-leg__status--${row.badgeTone}`}>{LEG_STATUS_LABELS[row.leg.status]}</span>
                    </div>
                    <dl className="daemon-proxy-leg__facts">
                      {[
                        ['耗时', `${row.leg.elapsedMs} ms`, true] as const,
                        ['路径', row.proxyText, false] as const,
                        ...(row.leg.exitAddress ? [['出口', row.leg.exitAddress, true] as const] : []),
                        ...(row.leg.location ? [['地区', row.leg.location, false] as const] : []),
                      ].map(([k, v, mono]) => (
                        <div key={k} className="daemon-proxy-leg__fact">
                          <dt>{k}</dt>
                          <dd className={mono ? 'daemon-proxy-leg__mono' : undefined}>{v}</dd>
                        </div>
                      ))}
                    </dl>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
        </div>
      </form>
    </Dialog>
  );
}
