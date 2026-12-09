/**
 * Decision record (dev-org-request & critic-531, 2026-12-09):
 * - Placed in impl/request/ to keep impl/sections/ direct file count unchanged
 *   (MINOR-3).
 * - useCountdown derives remaining ms synchronously from targetMs - Date.now()
 *   on every render so transitioning from null to a future timestamp never
 *   flashes 0 / enabled on the first frame (MINOR-1).
 * - RequestJoin disables the primary submit button and blocks form submission
 *   (including Enter) while REQUEST_PENDING retryAfterMs is active for the same
 *   address (MAJOR-1); editing the input clears awaiting state and re-enables.
 * - RequestPolicyControl tracks pendingTarget (true/false/null) so only the
 *   clicked button shows loading while the other stays disabled (NIT-1).
 */
import { useEffect, useRef, useState } from 'react';
import { Button, Field, Notice, Stepper, type StepDefinition } from '../../../../components/primitives';
import { ORG_COPY, ORG_REQUEST_FAILURES } from '../domain/copy';
import type { JoinStep, OrgAddressView, OrgDetail, OrgSummary } from '../domain/types';
import { validateOrgAddress } from '../domain/validation';
import { resultMessage, type WorkspaceApi } from '../workspace/api';

const JOIN_STEPS: readonly JoinStep[] = ['connect', 'join', 'register', 'peers'];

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

function formatClock(timestampMs: number): string {
  const when = new Date(timestampMs);
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${pad(when.getHours())}:${pad(when.getMinutes())}:${pad(when.getSeconds())}`;
}

/** 同步计算距目标时刻的剩余毫秒数，并按秒级边界调度重渲染直至归零。 */
export function useCountdown(targetMs: number | null): number {
  const [, setTick] = useState(0);
  const remaining = targetMs === null ? 0 : Math.max(0, targetMs - Date.now());

  useEffect(() => {
    if (targetMs === null) return;
    const left = Math.max(0, targetMs - Date.now());
    if (left === 0) return;

    let timer: ReturnType<typeof setTimeout> | null = null;
    const schedule = () => {
      const current = Math.max(0, targetMs - Date.now());
      setTick((value) => value + 1);
      if (current === 0) return;
      const delay = current > 1000 ? ((current - 1) % 1000) + 1 : current;
      timer = setTimeout(schedule, delay);
    };
    const initialDelay = left > 1000 ? ((left - 1) % 1000) + 1 : left;
    timer = setTimeout(schedule, initialDelay);
    return () => {
      if (timer !== null) clearTimeout(timer);
    };
  }, [targetMs]);

  return remaining;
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

/** 组织页「邀请」区内的组织地址展示与复制区块（仅对有邀请权限的角色渲染）。 */
export function OrgAddressPanel({ api }: { readonly api: WorkspaceApi }) {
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
    if (state.kind !== 'ok') return;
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
      <h3 id="org-address-heading" className="org-subheading">
        {ORG_COPY.orgAddressTitle}
      </h3>
      <p className="org-muted">{ORG_COPY.orgAddressHint}</p>
      <div className="org-actions">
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
      {state.kind === 'ok' ? (
        <div className="org-guide" data-inline-feedback="secret" data-org-address-result="">
          <dl className="org-facts">
            <div>
              <dt>{ORG_COPY.orgAddressLabel}</dt>
              <dd>
                <code className="org-code" data-org-address-text="">
                  {state.result.address}
                </code>
              </dd>
            </div>
          </dl>
          <div className="org-actions">
            <Button type="button" variant="secondary" onClick={() => void copyAddress()}>
              {ORG_COPY.copyLink}
            </Button>
          </div>
          {copyStatus.kind === 'ok' ? (
            <p className="org-copy-result" role="status" aria-live="polite" data-inline-feedback="secret">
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

type RequestJoinState =
  | { readonly kind: 'idle' }
  | { readonly kind: 'pending' }
  | { readonly kind: 'running'; readonly step: JoinStep }
  | { readonly kind: 'joined'; readonly org: OrgSummary }
  | {
      readonly kind: 'awaiting';
      readonly address: string;
      readonly requestId?: string;
      readonly resumeAt: number;
    }
  | {
      readonly kind: 'failed';
      readonly reason: string;
      readonly next: string;
      readonly rateLimitAt: number | null;
    }
  | { readonly kind: 'unknown'; readonly message: string };

/** 通过组织地址申请加入（org.request），支持 REQUEST_PENDING 显式续查与限流冷却。 */
export function RequestJoin({ api }: { readonly api: WorkspaceApi }) {
  const [address, setAddress] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [state, setState] = useState<RequestJoinState>({ kind: 'idle' });
  const [rateLimitUntil, setRateLimitUntil] = useState<number | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const inFlight = useRef(false);
  const requestGen = useRef(0);
  const requestJoin = api.gateway.requestJoin;

  useEffect(() => {
    return () => {
      requestGen.current += 1;
    };
  }, []);

  const pendingTarget = state.kind === 'awaiting' ? state.resumeAt : null;
  const pendingRemaining = useCountdown(pendingTarget);
  const rateLimitRemaining = useCountdown(rateLimitUntil);
  const busy = state.kind === 'pending' || state.kind === 'running';
  const pendingLocked =
    state.kind === 'awaiting' && pendingRemaining > 0 && address.trim() === state.address;

  if (!requestJoin) return null;

  async function submit(rawAddress: string): Promise<void> {
    if (!requestJoin || inFlight.current) return;
    if (rateLimitUntil !== null && rateLimitUntil > Date.now()) return;
    const trimmed = rawAddress.trim();
    if (
      state.kind === 'awaiting' &&
      state.resumeAt > Date.now() &&
      trimmed === state.address
    ) {
      return;
    }
    const invalid = validateOrgAddress(rawAddress);
    setError(invalid);
    if (invalid) {
      inputRef.current?.focus();
      return;
    }
    if (!api.guard(ORG_COPY.requestJoin, 'requestJoin')) return;
    requestGen.current += 1;
    const gen = requestGen.current;
    inFlight.current = true;
    setState({ kind: 'pending' });
    try {
      const result = await requestJoin(trimmed, (step) => {
        if (gen !== requestGen.current) return;
        setState({ kind: 'running', step });
      });
      if (gen !== requestGen.current) return;
      if (result.kind === 'ok') {
        setAddress('');
        setRateLimitUntil(null);
        setState({ kind: 'joined', org: result.value });
        api.askSetCurrent(result.value);
        return;
      }
      if (result.kind === 'unavailable') {
        setState({ kind: 'idle' });
        return;
      }
      if (result.kind === 'failed' && result.unknown) {
        setState({ kind: 'unknown', message: result.message });
        return;
      }
      if (result.kind === 'failed' && result.code === 'REQUEST_PENDING') {
        const delayMs = result.retryAfterMs ?? 5000;
        setState({
          kind: 'awaiting',
          address: trimmed,
          ...(result.requestId ? { requestId: result.requestId } : {}),
          resumeAt: Date.now() + delayMs,
        });
        return;
      }
      if (result.kind === 'failed' && result.code === 'RATE_LIMITED') {
        const delayMs = result.retryAfterMs ?? 0;
        const limitAt = delayMs > 0 ? Date.now() + delayMs : null;
        setRateLimitUntil(limitAt);
        setState({
          kind: 'failed',
          reason: ORG_REQUEST_FAILURES.RATE_LIMITED.reason,
          next: ORG_REQUEST_FAILURES.RATE_LIMITED.next,
          rateLimitAt: limitAt,
        });
        return;
      }
      const known =
        result.kind === 'failed' && result.code ? ORG_REQUEST_FAILURES[result.code] : undefined;
      setState({
        kind: 'failed',
        reason: known?.reason ?? resultMessage(result) ?? ORG_COPY.unknown,
        next: known?.next ?? '请核对组织地址后再试',
        rateLimitAt: null,
      });
    } catch {
      if (gen !== requestGen.current) return;
      setState({ kind: 'unknown', message: ORG_COPY.requestUnknown });
    } finally {
      if (gen === requestGen.current) {
        inFlight.current = false;
      }
    }
  }

  const stepIndex = state.kind === 'running' ? JOIN_STEPS.indexOf(state.step) : -1;
  const steps: StepDefinition[] = JOIN_STEPS.map((step, index) => ({
    id: step,
    label: ORG_COPY.joinSteps[index],
    status:
      state.kind === 'joined'
        ? 'completed'
        : index < stepIndex
          ? 'completed'
          : index === stepIndex
            ? 'active'
            : 'pending',
  }));

  const pendingSeconds = Math.ceil(pendingRemaining / 1000);
  const rateLimitSeconds = Math.ceil(rateLimitRemaining / 1000);

  return (
    <form
      className="org-form"
      noValidate
      data-org-request-form=""
      onSubmit={(event) => {
        event.preventDefault();
        void submit(address);
      }}
    >
      <Field
        label={ORG_COPY.orgAddressLabel}
        htmlFor="org-request-address"
        hint={ORG_COPY.orgAddressInputHint}
        error={error ?? undefined}
        required
      >
        <input
          id="org-request-address"
          ref={inputRef}
          className="org-input"
          type="text"
          autoComplete="off"
          spellCheck={false}
          value={address}
          disabled={busy}
          onChange={(event) => {
            setAddress(event.target.value);
            if (error) setError(null);
            if (state.kind === 'awaiting') setState({ kind: 'idle' });
          }}
        />
      </Field>
      <div className="org-actions">
        <Button
          type="submit"
          variant="primary"
          loading={busy}
          disabled={busy || rateLimitRemaining > 0 || pendingLocked}
        >
          {busy ? ORG_COPY.processing : ORG_COPY.requestJoin}
        </Button>
      </div>
      {state.kind === 'running' || state.kind === 'joined' ? (
        <Stepper
          steps={steps}
          currentId={state.kind === 'running' ? JOIN_STEPS[Math.max(stepIndex, 0)] : 'none'}
          ariaLabel="加入进度"
          className="org-stepper"
        />
      ) : null}
      <div
        role="status"
        aria-live="polite"
        data-inline-feedback="flow"
        className={state.kind === 'joined' ? 'org-join-result org-join-result--joined' : 'org-join-result'}
      >
        {state.kind === 'joined' ? ORG_COPY.joined(state.org.name) : null}
      </div>
      {state.kind === 'awaiting' ? (
        <Notice
          tone="warning"
          role="status"
          title={ORG_COPY.requestPendingTitle}
          data-inline-feedback="flow"
        >
          <p className="org-policy-detail">
            {pendingRemaining > 0
              ? `请等待 ${pendingSeconds} 秒后再查询（${formatClock(state.resumeAt)} 后可再次查询）。`
              : '现在可以再次查询，请点击下方按钮用同一地址继续。'}
          </p>
          {state.requestId ? (
            <p className="org-muted">申请编号：{state.requestId}</p>
          ) : null}
          <div className="org-actions">
            <Button
              type="button"
              variant="secondary"
              disabled={busy || pendingRemaining > 0}
              onClick={() => void submit(state.address)}
            >
              {ORG_COPY.resumeRequest}
            </Button>
          </div>
        </Notice>
      ) : null}
      {state.kind === 'failed' ? (
        <Notice
          tone="danger"
          role="alert"
          title={ORG_COPY.requestFailed(state.reason)}
          data-inline-feedback="state"
        >
          {state.rateLimitAt !== null && rateLimitRemaining > 0
            ? `请等待 ${rateLimitSeconds} 秒后再试（${formatClock(state.rateLimitAt)} 后）。`
            : state.next}
        </Notice>
      ) : null}
      {state.kind === 'unknown' ? (
        <Notice tone="warning" role="status" data-inline-feedback="state">
          {state.message}
        </Notice>
      ) : null}
    </form>
  );
}

type PolicyFeedback =
  | { readonly kind: 'idle' }
  | { readonly kind: 'failed'; readonly message: string; readonly rateLimitAt: number | null }
  | { readonly kind: 'unknown'; readonly message: string };

interface LocalPolicyOverride {
  readonly orgId: string;
  readonly detailRef: OrgDetail | null;
  readonly accept: boolean;
}

/** 组织设置「基础信息」内的接受申请开关：从 org.network 读取现值，键缺失时显示状态未知。 */
export function RequestPolicyControl({ api }: { readonly api: WorkspaceApi }) {
  const { org, detail, perms, gateway } = api;
  const setRequestPolicy = gateway.setRequestPolicy;
  const [pendingTarget, setPendingTarget] = useState<boolean | null>(null);
  const [feedback, setFeedback] = useState<PolicyFeedback>({ kind: 'idle' });
  const [localOverride, setLocalOverride] = useState<LocalPolicyOverride | null>(null);
  const [rateLimitUntil, setRateLimitUntil] = useState<number | null>(null);
  const inFlight = useRef(false);
  const requestGen = useRef(0);

  useEffect(() => {
    requestGen.current += 1;
    inFlight.current = false;
    setPendingTarget(null);
    setFeedback({ kind: 'idle' });
    setLocalOverride(null);
    setRateLimitUntil(null);
    return () => {
      requestGen.current += 1;
    };
  }, [org?.id]);

  const rateLimitRemaining = useCountdown(rateLimitUntil);
  const busy = pendingTarget !== null;

  if (!org || !perms.invite || !setRequestPolicy) return null;

  const detailPolicy =
    detail && typeof detail.acceptRequests === 'boolean' ? detail.acceptRequests : null;
  const currentPolicy: boolean | null =
    detailPolicy !== null
      ? detailPolicy
      : localOverride !== null &&
          localOverride.orgId === org.id &&
          localOverride.detailRef === detail
        ? localOverride.accept
        : null;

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
        setLocalOverride({ orgId: org.id, detailRef: detail, accept: outcome.value.accept });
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
          <h3 id="org-accept-requests-label" className="org-subheading">
            {ORG_COPY.acceptRequests}
          </h3>
          <p id="org-accept-requests-hint" className="org-muted">
            {ORG_COPY.acceptRequestsHint}
          </p>
        </div>
        <div className="org-policy-card__control">
          <span className="org-status" data-org-request-policy-state="">
            {statusText}
          </span>
          {currentPolicy !== null ? (
            <button
              type="button"
              role="switch"
              className="org-switch"
              aria-checked={currentPolicy}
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
      {currentPolicy === null ? (
        <div className="org-actions">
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
