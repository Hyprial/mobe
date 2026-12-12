/**
 * Decision record (ppx-v2 shared daemon proxy dialog, 2026-12-12):
 * - Single shared proxy editor opened from the current Device page and pre-login page.
 * - SET AND TEST ONLY: Auto/Off/Custom segmented control, conditional address, exclusions,
 *   Test disclosure (public destination, direct vs proxy comparison, no retry) via shared Notice,
 *   and Save/Reset/Test via shared Dialog/Button primitives.
 * - The daemon owns proxy grammar, normalization and caps. The UI checks only Custom completeness
 *   and immediately clears and rejects credential-bearing input/paste (`@`).
 * - No backend yet: shows unread status without inventing values, never persists state, makes zero
 *   requests, and reports Save/Reset/Test through useNotifyUnavailable.
 */
import {
  useEffect,
  useId,
  useRef,
  useState,
  type ClipboardEvent,
  type FormEvent,
  type KeyboardEvent,
} from 'react';
import { useNotifyUnavailable } from '../../../../components/notifications';
import { Dialog, Field, Notice } from '../../../../components/primitives';

export interface DaemonProxyDialogProps {
  readonly open: boolean;
  readonly onClose: () => void;
}

type ProxyMode = 'auto' | 'off' | 'custom';

interface ModeOption {
  readonly id: ProxyMode;
  readonly label: string;
  readonly hint: string;
}

const MODE_OPTIONS: readonly ModeOption[] = [
  { id: 'auto', label: '自动', hint: '跟随启动环境与系统代理。' },
  { id: 'off', label: '关闭', hint: '不经代理，直连网络。' },
  { id: 'custom', label: '自定义', hint: '使用下方 HTTP 代理地址。' },
];

const UNREAD_HINT = '选择模式后可填写配置。';
const CREDENTIAL_REJECTED = '已清除包含凭据的地址，代理地址不能包含用户名或密码。';

function hasCredentialMarker(value: string): boolean {
  return value.includes('@');
}

export function DaemonProxyDialog({ open, onClose }: DaemonProxyDialogProps) {
  const notifyUnavailable = useNotifyUnavailable();
  const modeLabelId = useId();
  const endpointId = useId();
  const exclusionsId = useId();
  const formRef = useRef<HTMLFormElement>(null);
  const groupRef = useRef<HTMLDivElement>(null);

  const [mode, setMode] = useState<ProxyMode | null>(null);
  const [endpoint, setEndpoint] = useState('');
  const [noProxyText, setNoProxyText] = useState('');
  const [endpointError, setEndpointError] = useState<string | undefined>(undefined);

  useEffect(() => {
    if (!open) return;
    setMode(null);
    setEndpoint('');
    setNoProxyText('');
    setEndpointError(undefined);
  }, [open]);

  const activeHint =
    mode === null
      ? UNREAD_HINT
      : (MODE_OPTIONS.find((option) => option.id === mode)?.hint ?? UNREAD_HINT);

  function selectMode(next: ProxyMode): void {
    setMode(next);
    if (next !== 'custom') setEndpointError(undefined);
  }

  function handleSegmentKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number): void {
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
    const pasted = event.clipboardData.getData('text');
    if (!hasCredentialMarker(pasted)) return;
    event.preventDefault();
    setEndpoint('');
    setEndpointError(CREDENTIAL_REJECTED);
  }

  function handleEndpointChange(nextValue: string): void {
    if (hasCredentialMarker(nextValue)) {
      setEndpoint('');
      setEndpointError(CREDENTIAL_REJECTED);
      return;
    }
    setEndpoint(nextValue);
    if (endpointError) setEndpointError(undefined);
  }

  function handleSubmit(event: FormEvent): void {
    event.preventDefault();
    if (mode === 'custom') {
      if (hasCredentialMarker(endpoint)) {
        setEndpoint('');
        setEndpointError(CREDENTIAL_REJECTED);
        return;
      }
      if (!endpoint.trim()) {
        setEndpointError('请填写代理地址。');
        return;
      }
    }
    notifyUnavailable('保存代理设置', { source: 'daemon-proxy-save' });
  }

  function handleReset(): void {
    notifyUnavailable('重置代理设置', { source: 'daemon-proxy-reset' });
  }

  function handleTest(): void {
    notifyUnavailable('测试代理连接', { source: 'daemon-proxy-test' });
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
        { label: '重置', variant: 'secondary', onClick: handleReset },
        { label: '测试连接', variant: 'secondary', onClick: handleTest },
        {
          label: '保存',
          variant: 'primary',
          onClick: () => formRef.current?.requestSubmit(),
        },
      ]}
    >
      <form ref={formRef} className="daemon-proxy-form" onSubmit={handleSubmit} noValidate>
        <dl className="daemon-proxy-status">
          <dt className="daemon-proxy-status__label">当前设置</dt>
          <dd className="daemon-proxy-status__value">尚未读取</dd>
        </dl>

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
        >
          <textarea
            id={exclusionsId}
            className="daemon-proxy-code-field"
            rows={2}
            placeholder="每行一项，或用逗号分隔"
            value={noProxyText}
            autoComplete="off"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            onChange={(event) => setNoProxyText(event.target.value)}
          />
        </Field>

        <Notice tone="neutral" className="daemon-proxy-disclosure">
          测试说明：向固定公开目标单次探测，对比直连与代理路径，不自动重试。
        </Notice>
      </form>
    </Dialog>
  );
}
