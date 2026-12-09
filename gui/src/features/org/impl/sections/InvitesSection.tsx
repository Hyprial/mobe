/**
 * Decision record (dev-invite-link, 2026-12-09):
 * - org.invite({ org }) no longer accepts a recipient account; SendInvite drops
 *   the member-account field and account validation, invokes createInvite(orgId)
 *   directly, and displays the one-time link inline with expiry and copy actions.
 * - The link is a one-time credential: never written to logs, toasts, storage,
 *   or URL; cleared immediately when switching organizations or unmounting, and
 *   late in-flight responses from a previous org/mount are discarded.
 * - Failure (role="alert", tone="danger") and unknown outcome (role="status",
 *   tone="warning") are rendered separately without faking success or retrying.
 * - Received invites / claimInvite have no P1 daemon contract method and are
 *   removed; InvitesSection keeps send (owner), join-by-link, and mailbox
 *   request-join segments.
 *
 * Decision record (dev-org-request, 2026-12-09):
 * - SendInvite embeds OrgAddressPanel when gateway.getOrgAddress is provided.
 * - InvitesSection exposes the parallel 'request' segment («申请加入») when
 *   gateway.requestJoin is provided.
 */
import { useEffect, useRef, useState } from 'react';
import { Button, Field, Icon, Notice, Stepper, type StepDefinition } from '../../../../components/primitives';
import { JOIN_FAILURES, ORG_COPY, zh } from '../domain/copy';
import type { InviteResult, JoinStep, OrgSummary } from '../domain/types';
import { validateInviteLink } from '../domain/validation';
import { resultMessage, type WorkspaceApi } from '../workspace/api';
import { SectionHeader, TabList, TabPanel, type TabItem } from '../workspace/controls';
import { OrgAddressPanel, RequestJoin } from '../request/OrgRequestPanels';

type Segment = 'send' | 'join' | 'request';

const JOIN_STEPS: readonly JoinStep[] = ['connect', 'join', 'register', 'peers'];

async function writeClipboard(text: string): Promise<boolean> {
  const clipboard = typeof navigator === 'undefined' ? undefined : navigator.clipboard;
  if (!text || !clipboard?.writeText) {
    return false;
  }
  try {
    await clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

/** 邀请：发出邀请｜用邀请链接加入｜申请加入。 */
export function InvitesSection({ api }: { readonly api: WorkspaceApi }) {
  const segments: TabItem<Segment>[] = [];
  if (api.perms.invite) {
    segments.push({ id: 'send', label: '发出邀请' });
  }
  segments.push({ id: 'join', label: ORG_COPY.joinByLink });
  if (api.gateway.requestJoin) {
    segments.push({ id: 'request', label: ORG_COPY.requestJoin });
  }
  const requested = api.intent?.segment;
  const initial = segments.some((item) => item.id === requested)
    ? (requested as Segment)
    : segments[0].id;
  const [segment, setSegment] = useState<Segment>(initial);

  return (
    <div className="org-section" data-org-section="invites">
      <SectionHeader title="邀请" />
      {api.org && !api.perms.invite ? (
        <p className="org-muted">{ORG_COPY.inviteOwnerOnly}</p>
      ) : null}
      <TabList
        items={segments}
        value={segment}
        onChange={setSegment}
        label="邀请分组"
        idPrefix="org-invites"
        variant="segments"
        narrowLabel="邀请分组"
      />
      <TabPanel idPrefix="org-invites" value={segment}>
        {segment === 'send' ? <SendInvite api={api} /> : null}
        {segment === 'join' ? <JoinByLink api={api} /> : null}
        {segment === 'request' ? <RequestJoin api={api} /> : null}
      </TabPanel>
    </div>
  );
}

type InviteState =
  | { readonly kind: 'idle' }
  | { readonly kind: 'ok'; readonly result: InviteResult }
  | { readonly kind: 'failed'; readonly message: string }
  | { readonly kind: 'unknown'; readonly message: string };

type CopyStatus =
  | { readonly kind: 'idle' }
  | { readonly kind: 'ok'; readonly message: string }
  | { readonly kind: 'failed'; readonly message: string };

function SendInvite({ api }: { readonly api: WorkspaceApi }) {
  const [state, setState] = useState<InviteState>({ kind: 'idle' });
  const [copyStatus, setCopyStatus] = useState<CopyStatus>({ kind: 'idle' });
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const requestGen = useRef(0);
  const org = api.org;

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

  async function submit(): Promise<void> {
    if (!org || inFlight.current) return;
    if (!api.guard(ORG_COPY.generateInvite, 'createInvite')) return;
    requestGen.current += 1;
    const gen = requestGen.current;
    inFlight.current = true;
    setBusy(true);
    setState({ kind: 'idle' });
    setCopyStatus({ kind: 'idle' });
    try {
      const outcome = await api.gateway.createInvite(org.id);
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
            ? ORG_COPY.inviteFailed(outcome.message)
            : (resultMessage(outcome) ?? ORG_COPY.unknown),
      });
    } catch {
      if (gen !== requestGen.current) return;
      setState({ kind: 'unknown', message: ORG_COPY.inviteUnknown });
    } finally {
      if (gen === requestGen.current) {
        inFlight.current = false;
        setBusy(false);
      }
    }
  }

  async function copy(kind: 'link' | 'command'): Promise<void> {
    if (state.kind !== 'ok') return;
    const gen = requestGen.current;
    const text = kind === 'link' ? state.result.link : state.result.joinCommand;
    const ok = await writeClipboard(text);
    if (gen !== requestGen.current) return;
    setCopyStatus(
      ok
        ? { kind: 'ok', message: `${ORG_COPY.copied}${kind === 'link' ? '邀请链接' : '加入命令'}` }
        : { kind: 'failed', message: ORG_COPY.copyFailed },
    );
  }

  return (
    <div className="org-form" data-dev-ui="DEV-UI-ORG-005">
      {org ? (
        <p className="org-muted">
          {zh`为 ${org.name} 生成一次性邀请链接；对方通过链接加入后才会出现在成员列表中。`}
        </p>
      ) : null}
      <div className="org-actions">
        <Button
          type="button"
          variant={state.kind === 'ok' ? 'secondary' : 'primary'}
          loading={busy}
          disabled={!org || busy}
          leadingIcon={<Icon name="paper-plane-tilt" size="sm" />}
          onClick={() => void submit()}
        >
          {busy ? ORG_COPY.generatingInvite : ORG_COPY.generateInvite}
        </Button>
      </div>
      {state.kind === 'ok' ? (
        <div className="org-guide" data-inline-feedback="secret" data-org-invite-result="">
          <p className="org-muted">{ORG_COPY.inviteSecretHint}</p>
          <dl className="org-facts">
            <div>
              <dt>邀请链接</dt>
              <dd>
                <code className="org-code" data-org-invite-link="">
                  {state.result.link}
                </code>
              </dd>
            </div>
            {state.result.joinCommand ? (
              <div>
                <dt>加入命令</dt>
                <dd>
                  <code className="org-code">{state.result.joinCommand}</code>
                </dd>
              </div>
            ) : null}
            <div>
              <dt>有效期</dt>
              <dd>
                {state.result.expiresAt
                  ? `${ORG_COPY.inviteOneTimeNote}（${state.result.expiresAt} 前）`
                  : ORG_COPY.inviteOneTimeNote}
              </dd>
            </div>
          </dl>
          <div className="org-actions">
            <Button type="button" variant="primary" onClick={() => void copy('link')}>
              {ORG_COPY.copyLink}
            </Button>
            {state.result.joinCommand ? (
              <Button type="button" variant="secondary" onClick={() => void copy('command')}>
                {ORG_COPY.copyCommand}
              </Button>
            ) : null}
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
      <OrgAddressPanel api={api} />
    </div>
  );
}

type JoinState =
  | { readonly kind: 'idle' }
  | { readonly kind: 'pending' }
  | { readonly kind: 'running'; readonly step: JoinStep }
  | { readonly kind: 'joined'; readonly org: OrgSummary }
  | {
      readonly kind: 'failed';
      readonly step: JoinStep;
      readonly reason: string;
      readonly next: string;
      readonly retry: boolean;
    }
  | { readonly kind: 'unknown'; readonly message: string };

function JoinByLink({ api }: { readonly api: WorkspaceApi }) {
  const [link, setLink] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [state, setState] = useState<JoinState>({ kind: 'idle' });
  const inputRef = useRef<HTMLInputElement>(null);
  const inFlight = useRef(false);
  const busy = state.kind === 'pending' || state.kind === 'running';

  async function submit(): Promise<void> {
    if (inFlight.current) return;
    const invalid = validateInviteLink(link);
    setError(invalid);
    if (invalid) {
      inputRef.current?.focus();
      return;
    }
    if (!api.guard(ORG_COPY.join, 'joinByLink')) return;
    inFlight.current = true;
    const value = link.trim();
    setLink('');
    setState({ kind: 'pending' });
    let lastStep: JoinStep = 'connect';
    try {
      const result = await api.gateway.joinByLink(value, (step) => {
        lastStep = step;
        setState({ kind: 'running', step });
      });
      if (result.kind === 'ok') {
        setState({ kind: 'joined', org: result.value });
        api.askSetCurrent(result.value);
        return;
      }
      if (result.kind === 'unavailable') {
        setLink(value);
        setState({ kind: 'idle' });
        return;
      }
      if (result.kind === 'failed' && result.unknown) {
        setState({ kind: 'unknown', message: result.message });
        return;
      }
      const known =
        result.kind === 'failed' && result.code ? JOIN_FAILURES[result.code] : undefined;
      setState({
        kind: 'failed',
        step: lastStep,
        reason: known?.reason ?? resultMessage(result) ?? ORG_COPY.unknown,
        next: known?.next ?? '请检查邀请链接后重试',
        retry: known?.retry ?? true,
      });
    } catch {
      setState({ kind: 'unknown', message: ORG_COPY.joinUnknown });
    } finally {
      inFlight.current = false;
    }
  }

  const stepIndex =
    state.kind === 'running' || state.kind === 'failed' ? JOIN_STEPS.indexOf(state.step) : -1;
  const steps: StepDefinition[] = JOIN_STEPS.map((step, index) => ({
    id: step,
    label: ORG_COPY.joinSteps[index],
    status:
      state.kind === 'joined'
        ? 'completed'
        : index < stepIndex
          ? 'completed'
          : index === stepIndex
            ? state.kind === 'failed'
              ? 'failed'
              : 'active'
            : 'pending',
  }));

  return (
    <form
      className="org-form"
      noValidate
      data-dev-ui="DEV-UI-ORG-006"
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
    >
      <Field
        label={ORG_COPY.inviteLinkLabel}
        htmlFor="org-join-invite-link"
        hint="粘贴邀请链接或加入命令。"
        error={error ?? undefined}
        required
      >
        <input
          id="org-join-invite-link"
          ref={inputRef}
          className="org-input"
          type="password"
          autoComplete="off"
          spellCheck={false}
          value={link}
          disabled={busy}
          onChange={(event) => setLink(event.target.value)}
        />
      </Field>
      <div className="org-actions">
        <Button type="submit" variant="primary" loading={busy}>
          {busy ? ORG_COPY.processing : ORG_COPY.join}
        </Button>
      </div>
      {state.kind === 'running' || state.kind === 'joined' || state.kind === 'failed' ? (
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
        className={state.kind === 'joined' ? 'org-join-result org-join-result--joined' : 'org-join-result'}
      >
        {state.kind === 'joined' ? ORG_COPY.joined(state.org.name) : null}
      </div>
      {state.kind === 'failed' ? (
        <Notice
          tone="danger"
          role="alert"
          title={ORG_COPY.joinFailed(state.reason)}
          action={
            state.retry
              ? {
                  label: '重试',
                  onClick: () => {
                    setState({ kind: 'idle' });
                    inputRef.current?.focus();
                  },
                }
              : undefined
          }
        >
          {state.next}
        </Notice>
      ) : null}
      {state.kind === 'unknown' ? (
        <Notice tone="warning" role="status">
          {state.message}
        </Notice>
      ) : null}
    </form>
  );
}
