import { useEffect, useRef, useState } from 'react';
import { Button, Notice } from '../../../../components/primitives';
import { ORG_COPY } from '../domain/copy';
import type { OrgAddressView } from '../domain/types';
import { resultMessage, type WorkspaceApi } from '../workspace/api';
import { useCountdown } from './use-countdown';

type AddressApi = Pick<WorkspaceApi, 'org' | 'gateway' | 'guard'>;
type PolicyApi = AddressApi & Pick<WorkspaceApi, 'detail'>;

async function writeClipboard(text: string): Promise<boolean> {
  const clipboard = typeof navigator === 'undefined' ? undefined : navigator.clipboard;
  if (!text || !clipboard?.writeText) return false;
  try {
    await clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

type AddressState =
  | { readonly kind: 'idle' }
  | { readonly kind: 'ok'; readonly result: OrgAddressView }
  | { readonly kind: 'failed'; readonly message: string }
  | { readonly kind: 'unknown'; readonly message: string };

type CopyStatus =
  | { readonly kind: 'idle' }
  | { readonly kind: 'ok'; readonly message: string }
  | { readonly kind: 'failed'; readonly message: string };

/** 组织管理页的组织地址展示与复制。 */
export function OrgAddressPanel({ api }: { readonly api: PolicyApi }) {
  const [state, setState] = useState<AddressState>({ kind: 'idle' });
  const [copyStatus, setCopyStatus] = useState<CopyStatus>({ kind: 'idle' });
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const requestGen = useRef(0);
  const org = api.org;
  const getOrgAddress = api.gateway.getOrgAddress;

  useEffect(() => {
    requestGen.current += 1;
    inFlight.current = false;
    setBusy(false);
    setState({ kind: 'idle' });
    setCopyStatus({ kind: 'idle' });
    return () => {
      requestGen.current += 1;
    };
  }, [org?.id]);

  const closed = api.detail?.acceptRequests === false;
  useEffect(() => {
    if (!closed) return;
    requestGen.current += 1;
    inFlight.current = false;
    setBusy(false);
    setState((previous) => previous.kind === 'ok' ? { kind: 'idle' } : previous);
    setCopyStatus({ kind: 'idle' });
  }, [closed]);

  if (!getOrgAddress) return null;

  async function loadAddress(): Promise<void> {
    if (!org || !getOrgAddress || inFlight.current) return;
    if (!api.guard(ORG_COPY.showOrgAddress, 'getOrgAddress')) return;
    requestGen.current += 1;
    const gen = requestGen.current;
    inFlight.current = true;
    setBusy(true);
    setState({ kind: 'idle' });
    setCopyStatus({ kind: 'idle' });
    try {
      const outcome = await getOrgAddress(org.id);
      if (gen !== requestGen.current) return;
      if (outcome.kind === 'unavailable') return;
      if (outcome.kind === 'ok') {
        setState({ kind: 'ok', result: outcome.value });
        return;
      }
      if (outcome.kind === 'failed' && outcome.unknown) {
        setState({ kind: 'unknown', message: outcome.message });
        return;
      }
      setState({
        kind: 'failed',
        message:
          outcome.kind === 'failed'
            ? ORG_COPY.orgAddressFailed(outcome.message)
            : (resultMessage(outcome) ?? ORG_COPY.unknown),
      });
    } catch {
      if (gen !== requestGen.current) return;
      setState({ kind: 'unknown', message: ORG_COPY.orgAddressUnknown });
    } finally {
      if (gen === requestGen.current) {
        inFlight.current = false;
        setBusy(false);
      }
    }
  }

  async function copyAddress(): Promise<void> {
    if (closed || state.kind !== 'ok') return;
    const gen = requestGen.current;
    const ok = await writeClipboard(state.result.address);
    if (gen !== requestGen.current) return;
    setCopyStatus(
      ok
        ? { kind: 'ok', message: `${ORG_COPY.copied}组织地址` }
        : { kind: 'failed', message: ORG_COPY.copyFailed },
    );
  }

  return (
    <section className="org-address-block" aria-labelledby="org-address-heading" data-org-address-panel="">
      <h3 id="org-address-heading" className="org-request-panel__title">
        {ORG_COPY.orgAddressTitle}
      </h3>
      <p className="org-request-panel__hint">{ORG_COPY.orgAddressHint}</p>
      <div className="org-request-panel__actions">
        <Button
          type="button"
          variant="secondary"
          loading={busy}
          disabled={!org || busy}
          onClick={() => void loadAddress()}
        >
          {busy ? ORG_COPY.loadingOrgAddress : ORG_COPY.showOrgAddress}
        </Button>
      </div>
      {state.kind === 'ok' && !closed ? (
        <div className="org-address-block__result" data-inline-feedback="secret" data-org-address-result="">
          <dl className="org-address-block__facts">
            <div>
              <dt>{ORG_COPY.orgAddressLabel}</dt>
              <dd>
                <code className="org-address-block__code" data-org-address-text="">
                  {state.result.address}
                </code>
              </dd>
            </div>
          </dl>
          <div className="org-request-panel__actions">
            <Button type="button" variant="secondary" onClick={() => void copyAddress()}>
              复制组织地址
            </Button>
          </div>
          {copyStatus.kind === 'ok' ? (
            <p className="org-address-block__copy-feedback" role="status" aria-live="polite" data-inline-feedback="secret">
              {copyStatus.message}
            </p>
          ) : null}
          {copyStatus.kind === 'failed' ? (
            <Notice tone="danger" role="alert" data-inline-feedback="state">
              {copyStatus.message}
            </Notice>
          ) : null}
        </div>
      ) : null}
      {state.kind === 'failed' ? (
        <Notice tone="danger" role="alert" data-inline-feedback="state">
          {state.message}
        </Notice>
      ) : null}
      {state.kind === 'unknown' ? (
        <Notice tone="warning" role="status" data-inline-feedback="state">
          {state.message}
        </Notice>
      ) : null}
    </section>
  );
}

type PolicyFeedback =
  | { readonly kind: 'idle' }
  | { readonly kind: 'failed'; readonly message: string; readonly rateLimitAt: number | null }
  | { readonly kind: 'unknown'; readonly message: string };

/** 组织设置「基础信息」内的接受申请开关：从 org.network 读取现值，键缺失时显示状态未知。 */
export function RequestPolicyControl({ api }: { readonly api: PolicyApi }) {
  const { org, detail, gateway } = api;
  const setRequestPolicy = gateway.setRequestPolicy;
  const [pendingTarget, setPendingTarget] = useState<boolean | null>(null);
  const [feedback, setFeedback] = useState<PolicyFeedback>({ kind: 'idle' });
  const [localPolicy, setLocalPolicy] = useState<boolean | null>(null);
  const [rateLimitUntil, setRateLimitUntil] = useState<number | null>(null);
  const inFlight = useRef(false);
  const requestGen = useRef(0);

  useEffect(() => {
    requestGen.current += 1;
    inFlight.current = false;
    setPendingTarget(null);
    setFeedback({ kind: 'idle' });
    setLocalPolicy(null);
    setRateLimitUntil(null);
    return () => {
      requestGen.current += 1;
    };
  }, [org?.id]);

  const rateLimitRemaining = useCountdown(rateLimitUntil);
  const busy = pendingTarget !== null;

  if (!org || !setRequestPolicy) return null;

  const currentPolicy = detail?.acceptRequests ?? localPolicy;

  async function applyPolicy(nextAccept: boolean): Promise<void> {
    if (!org || !setRequestPolicy || inFlight.current) return;
    if (rateLimitUntil !== null && rateLimitUntil > Date.now()) return;
    if (!api.guard(ORG_COPY.acceptRequests, 'setRequestPolicy')) return;
    requestGen.current += 1;
    const gen = requestGen.current;
    inFlight.current = true;
    setPendingTarget(nextAccept);
    setFeedback({ kind: 'idle' });
    try {
      const outcome = await setRequestPolicy(org.id, nextAccept);
      if (gen !== requestGen.current) return;
      if (outcome.kind === 'unavailable') return;
      if (outcome.kind === 'ok') {
        setRateLimitUntil(null);
        setLocalPolicy(outcome.value.accept);
        return;
      }
      if (outcome.kind === 'failed' && outcome.unknown) {
        setFeedback({ kind: 'unknown', message: outcome.message });
        return;
      }
      if (outcome.kind === 'failed' && outcome.code === 'RATE_LIMITED') {
        const delayMs = outcome.retryAfterMs ?? 0;
        const limitAt = delayMs > 0 ? Date.now() + delayMs : null;
        setRateLimitUntil(limitAt);
        setFeedback({
          kind: 'failed',
          message: ORG_COPY.requestPolicyFailed(outcome.message),
          rateLimitAt: limitAt,
        });
        return;
      }
      setFeedback({
        kind: 'failed',
        message:
          outcome.kind === 'failed'
            ? ORG_COPY.requestPolicyFailed(outcome.message)
            : (resultMessage(outcome) ?? ORG_COPY.unknown),
        rateLimitAt: null,
      });
    } catch {
      if (gen !== requestGen.current) return;
      setFeedback({ kind: 'unknown', message: ORG_COPY.requestPolicyUnknown });
    } finally {
      if (gen === requestGen.current) {
        inFlight.current = false;
        setPendingTarget(null);
      }
    }
  }

  const statusText =
    currentPolicy === true
      ? ORG_COPY.acceptRequestsEnabled
      : currentPolicy === false
        ? ORG_COPY.acceptRequestsDisabled
        : ORG_COPY.acceptRequestsUnknown;
  const rateLimitSeconds = Math.ceil(rateLimitRemaining / 1000);

  return (
    <section
      className="org-policy-card"
      aria-labelledby="org-accept-requests-label"
      data-org-request-policy=""
    >
      <div className="org-policy-card__head">
        <div className="org-policy-card__copy">
          <h3 id="org-accept-requests-label" className="org-request-panel__title">
            {ORG_COPY.acceptRequests}
          </h3>
          <p id="org-accept-requests-hint" className="org-request-panel__hint">
            {ORG_COPY.acceptRequestsHint}
          </p>
        </div>
        <div className="org-policy-card__control">
          <span className="org-policy-card__status" data-org-request-policy-state="">
            {statusText}
          </span>
          {currentPolicy !== null ? (
            <button
              type="button"
              role="switch"
              className="org-switch"
              aria-checked={currentPolicy}
              aria-busy={busy}
              aria-labelledby="org-accept-requests-label"
              aria-describedby="org-accept-requests-hint"
              disabled={busy || rateLimitRemaining > 0}
              onClick={() => void applyPolicy(!currentPolicy)}
            >
              <span className="org-switch__thumb" aria-hidden="true" />
            </button>
          ) : null}
        </div>
      </div>
      {detail?.requestMailboxOpen === false ? (
        <Notice tone="info">{ORG_COPY.invitationRequired}</Notice>
      ) : null}
      {currentPolicy === null ? (
        <div className="org-request-panel__actions">
          <Button
            type="button"
            variant="secondary"
            loading={pendingTarget === true}
            disabled={busy || rateLimitRemaining > 0}
            onClick={() => void applyPolicy(true)}
          >
            {ORG_COPY.enableAcceptRequests}
          </Button>
          <Button
            type="button"
            variant="secondary"
            loading={pendingTarget === false}
            disabled={busy || rateLimitRemaining > 0}
            onClick={() => void applyPolicy(false)}
          >
            {ORG_COPY.disableAcceptRequests}
          </Button>
        </div>
      ) : null}
      {feedback.kind === 'failed' ? (
        <Notice tone="danger" role="alert" data-inline-feedback="state">
          {feedback.message}
          {feedback.rateLimitAt !== null && rateLimitRemaining > 0
            ? ` 请等待 ${rateLimitSeconds} 秒后再试。`
            : ''}
        </Notice>
      ) : null}
      {feedback.kind === 'unknown' ? (
        <Notice tone="warning" role="status" data-inline-feedback="state">
          {feedback.message}
        </Notice>
      ) : null}
    </section>
  );
}
