/**
 * Decision record (ppx-v2 shared daemon proxy dialog, 2026-12-12; ppx-n6-gui wiring):
 * - Single shared proxy editor opened from the current Device page and pre-login page.
 * - SET AND TEST ONLY: Auto/Off/Custom segmented control, conditional address, exclusions,
 *   Test disclosure (public destination, direct vs proxy comparison, no retry) via shared Notice,
 *   and Save/Reset/Test via shared Dialog/Button primitives.
 * - The daemon owns proxy grammar, normalization and caps. The UI checks only Custom completeness
 *   and immediately clears and rejects credential-bearing input/paste (`@`).
 * - Accepts an optional DaemonProxyApi built outside the view; unread/read-only falls back to useNotifyUnavailable.
 */
import {
  useId,
  useRef,
  type ClipboardEvent,
  type FormEvent,
  type KeyboardEvent,
} from 'react';
import { Button, Dialog, Field, Notice } from '../../../../components/primitives';
import type { DaemonProxyApi } from '../api/daemon-proxy-api';
import { MODE_OPTIONS, useDaemonProxyController } from './use-daemon-proxy-controller';

export interface DaemonProxyDialogProps {
  readonly open: boolean;
  readonly onClose: () => void;
  readonly api?: DaemonProxyApi;
}

export function DaemonProxyDialog({ open, onClose, api }: DaemonProxyDialogProps) {
  const modeLabelId = useId();
  const endpointId = useId();
  const exclusionsId = useId();
  const formRef = useRef<HTMLFormElement>(null);
  const groupRef = useRef<HTMLDivElement>(null);

  const {
    statusSummary, mode, modeHint: activeHint, endpoint, noProxyText, endpointError, noProxyError,
    busyKind, feedback, writeDisabled, selectMode, changeEndpoint: handleEndpointChange,
    rejectCredentialPaste, changeNoProxyText: handleNoProxyChange,
    reload, save, reset: handleReset, testConnection: handleTest,
  } = useDaemonProxyController({ open, api });
  const isBusy = busyKind !== 'idle';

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
        { label: '测试连接', variant: 'secondary', disabled: isBusy, onClick: handleTest },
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
          测试说明：向固定公开目标单次探测，对比直连与代理路径，不自动重试。
        </Notice>
      </form>
    </Dialog>
  );
}
