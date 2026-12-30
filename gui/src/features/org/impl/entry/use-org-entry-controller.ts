/*
 * Decision record (GUI rework P3 layer A, 2026-12-09; P3-plan §1.1, §1.2, §1.7):
 * - The controllers take the shell as a narrow interface (`OrgEntryShell`); the feature never imports `app/`.
 * - P3 is the only writer of the shell's `currentOrgId`: a switcher row, a created or joined organisation, and
 *   the reconcile effect that writes null once a ready list no longer has the viewed organisation. The reconcile
 *   effect lives in `useAccountOrgLine` because the shell calls that slot on every render, on every width.
 * - Actions go through the domain's reporting gateway, so a refused method notifies once, by the gateway. A mode
 *   whose method the catalogue refuses is not offered; with neither mode the join-or-create entries are absent.
 *   The gateway is labelled with the pressed control (创建组织, 加入组织), so an unavailable toast names it.
 * - The invitation draft and one-shot reference live only in this dialog. A link pasted before sign-in is the one
 *   exception: the shell holds it outside this dialog and hands it over as `HeldInvitation`, from where it is taken
 *   once and then never again. The dialog asks about the account shown and the link waits for that click; nothing
 *   starts it by itself, and only once `accountName` is known: the first session after sign-in can carry an
 *   account whose name is not there yet.
 * - The reset on an account change does not run for a held link, and never reaches the link itself, which lives in
 *   the shell. Every render of the shell can hand this dialog a new gateway object, and a reset would move the
 *   round on and drop the answer of the one `org.join` that was sent. Nothing of the dialog is kept across that
 *   join: there is no draft and no preview, and the account was confirmed by the click. Another account closes
 *   the dialog from the shell.
 * - After a success the dialog toasts, writes the new id, closes and opens the organisation's page. If the
 *   dialog was closed meanwhile, only the toast is shown: nothing navigates under the user.
 * - An organisation that was saved but not finished (#1672) is completed by sending the same space ID and name
 *   again. The space ID therefore stays with its name while the field is edited, and the outcome that asks for the
 *   second press is shown only while the create field holds that name. Another name is another organisation and
 *   gets its own ID: the daemon refuses a saved ID under a new name.
 * - Address requests accept surrounding whitespace and matching quotes at the operator boundary, then submit the
 *   validated canonical v2 bytes. Pending and unknown continuations retain that same canonical value for recheck.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { localMembership, membershipNotice, resolveRequestOrg, sameMembershipSnapshot, type MembershipTarget } from '../domain/membership';
import { useMembershipRecheck } from './use-membership-recheck';
import { useInviteEligibility } from './use-invite-eligibility';
import { useOrgDomain } from '../domain/context';
import {
  JOIN_FAILURES,
  JOIN_HOLDER_NOT_READY_FAILURE,
  JOIN_NOT_INVITED_FAILURE,
  ORG_COPY,
  ORG_REQUEST_FAILURES,
} from '../domain/copy';
import type { InvitePreview, JoinStep, OrgDomainSnapshot, OrgResult, OrgSummary } from '../domain/types';
import { useCountdown } from '../request/use-countdown';
import {
  normalizeOrgAddressInput,
  parseOrgAddressInput,
  validateInviteLink,
  validateOrgAddress,
  validateOrgName,
} from '../domain/validation';
import type { GuiRoute, ObjectPanelSubject, ShellPopover } from '../../../../state/routes';
import {
  accountOrgLine,
  objectOrgPillModel,
  orgPillModel,
  orgSwitcherRows,
  selectionFor,
  type ObjectOrgPillModel,
  type OrgPillModel,
  type OrgSwitcherRow,
} from './org-entry-view-model';

export interface OrgEntryShell {
  readonly route?: GuiRoute;
  readonly currentOrgId: string | null;
  readonly setCurrentOrgId: (orgId: string | null) => void;
  readonly popover: ShellPopover | null;
  readonly openPopover: (popover: ShellPopover) => void;
  readonly closePopover: () => void;
  readonly navigate: (route: GuiRoute) => void;
  readonly toast: (message: string) => void;
}

export type OrgDialogMode = 'create' | 'join' | 'request';

export function invitationVersion(raw: string): 'v3' | 'v4' | null {
  const link = raw.trim();
  const quoted = (link.startsWith("'") || link.startsWith('"')) && link.endsWith(link[0]);
  const code = quoted ? link.slice(1, -1).trim() : link;
  if (/^mobe:\/\/join\/*#v3\./.test(code) || code.startsWith('mobe-invite:v3:') || code.startsWith('v3.')) return 'v3';
  if (code.startsWith('mobe://join#v4.') || code.startsWith('mobe-invite:v4:') || code.startsWith('v4.')) return 'v4';
  return null;
}

const INVITE_WAIT_MS = 120_000;
const INVITE_EARLIER_WAIT_MAX_MS = 120_000;
const INVITE_FOLLOW_UP_MS = 30_000;
const JOIN_SLOW_WAIT_MS = 5_000;

function waitForInvite(delay: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const finish = () => {
      window.clearTimeout(timer);
      signal.removeEventListener('abort', finish);
      resolve();
    };
    const timer = window.setTimeout(finish, delay);
    signal.addEventListener('abort', finish, { once: true });
  });
}

function useDialogModes(): readonly OrgDialogMode[] {
  const domain = useOrgDomain();
  const modes: OrgDialogMode[] = [];
  if (domain.refusal('createOrg') === null) modes.push('create');
  const canCheck = domain.refusal('previewJoin') === null && domain.refusal('confirmJoin') === null;
  if (domain.refusal('joinByLink') === null || canCheck) modes.push('join');
  if (domain.gateway.requestJoin && domain.refusal('requestJoin') === null) modes.push('request');
  return modes;
}

export function useJoinOrCreate(shell: OrgEntryShell, entry: 'org-dialog' | 'org-join-dialog' = 'org-dialog'): (() => void) | undefined {
  const modes = useDialogModes();
  return modes.length > 0 ? () => shell.openPopover(entry) : undefined;
}

export interface OrgPillController {
  readonly model: OrgPillModel;
  readonly expanded: boolean;
  readonly onToggle: () => void;
  readonly onJoinOrCreate?: () => void;
  readonly onRetry: () => void;
}

export function useCurrentInviteOrg(currentOrgId: string | null): OrgSummary | null {
  const { snapshot, refusal, tabShown } = useOrgDomain();
  if (snapshot.status !== 'ready' || refusal('createInvite') !== null || !tabShown('invites')) return null;
  const id = currentOrgId ?? snapshot.currentOrgId;
  const org = snapshot.orgs?.find(row => row.id === id);
  if (!org || org.role !== 'owner' || snapshot.details[org.id]?.identityIssue || org.lifecycle !== 'active' || org.namePending || org.legacyActive
      || org.authorityDevice === false || (org.authority && org.authority.syncState !== 'ready')) return null;
  return org;
}

export function useOrgPill(shell: OrgEntryShell): OrgPillController {
  const domain = useOrgDomain();
  const expanded = shell.popover === 'org-switcher';
  const { phase, join } = useMembershipRecheck(shell, useJoinOrCreate(shell, 'org-join-dialog'));
  const model = orgPillModel(domain.snapshot, shell.currentOrgId);
  const checking = model.status === 'none' && phase !== 'idle';
  return {
    model: checking ? { status: phase === 'checking' ? 'loading' : 'error', current: null } : model,
    expanded,
    onToggle: () => (expanded ? shell.closePopover() : shell.openPopover('org-switcher')),
    onJoinOrCreate: join,
    onRetry: checking && join ? join : () => void domain.gateway.refresh(null),
  };
}

interface MembershipReview extends MembershipTarget {
  readonly round: number;
  readonly snapshot?: OrgDomainSnapshot;
}

function currentReview(review: MembershipReview, snapshot: OrgDomainSnapshot, round: number): boolean {
  return review.round === round && !!review.snapshot && sameMembershipSnapshot(review.snapshot, snapshot, review.orgId);
}

export interface OrgSwitcherController {
  readonly rows: readonly OrgSwitcherRow[];
  readonly checking: boolean;
  readonly failed: boolean;
  readonly onVerify?: (orgId: string) => void;
  readonly review?: { readonly orgId: string; readonly confirmed: boolean };
  readonly onSelect: (orgId: string) => void;
  readonly onRoster?: (orgId: string) => void;
  readonly onManage?: (orgId: string) => void;
  readonly onJoinOrCreate?: () => void;
}

export function useOrgSwitcher(shell: OrgEntryShell, manage: boolean, roster: boolean, owner?: string): OrgSwitcherController {
  const { gateway, snapshot, currentSnapshot, refusal, membershipReview } = useOrgDomain();
  const [intent] = useState(() => membershipReview?.current);
  const [review, setReview] = useState<MembershipReview>();
  const [selection, setSelection] = useState<MembershipTarget>();
  useLayoutEffect(() => {
    if (membershipReview) membershipReview.current = null;
  }, [membershipReview]);
  const rows = orgSwitcherRows(snapshot, shell.currentOrgId);
  const attempt = useRef(0);
  const [status, setStatus] = useState<'idle' | 'checking' | 'failed'>('idle');
  const target = review ?? (status === 'checking' ? selection : undefined);
  const canReview = !target || refusal('verifyMembership', target) === null;
  useLayoutEffect(() => {
    setStatus('idle');
    return () => { attempt.current += 1; };
  }, [gateway, owner, shell.currentOrgId, snapshot.orgs]);
  useLayoutEffect(() => {
    if (!canReview && status === 'checking') {
      attempt.current++;
      setStatus(review ? 'idle' : 'failed');
    }
    if (review?.snapshot && (!canReview || !currentReview(review, snapshot, attempt.current))) {
      setReview({ orgId: review.orgId, spaceId: review.spaceId, round: attempt.current });
    }
  }, [review, snapshot, canReview, status]);
  useLayoutEffect(() => { setReview(undefined); }, [gateway, owner, shell.currentOrgId]);
  return {
    rows,
    checking: status === 'checking',
    failed: status === 'failed',
    review: review && { orgId: review.orgId, confirmed: !!review.snapshot },
    onVerify: owner && owner === intent ? async orgId => {
      if (status === 'checking') return;
      const id = ++attempt.current;
      const org = snapshot.orgs?.find(row => row.id === orgId);
      const pending = { orgId, spaceId: org?.spaceId, round: id };
      setReview(pending);
      if (snapshot.status !== 'ready' || !org || !gateway.verifyMembership) return;
      const checked = { ...pending, snapshot };
      const isCurrent = () => currentReview(checked, currentSnapshot(), attempt.current) && refusal('verifyMembership', checked) === null;
      setStatus('checking');
      const verified = await gateway.verifyMembership(org, owner, isCurrent).then(result => result.kind === 'ok', () => false);
      if (id !== attempt.current) return;
      setStatus('idle');
      if (verified && isCurrent()) setReview(checked);
    } : undefined,
    onSelect: async (orgId) => {
      const id = ++attempt.current;
      setReview(undefined);
      const org = snapshot.orgs?.find(row => row.id === orgId);
      if (snapshot.status === 'ready' && org && (membershipNotice(org) || rows.some(row => (row.current || row.revoked) && row.id === orgId))) {
        shell.closePopover();
        void gateway.refresh(orgId);
        return;
      }
      if (!org || snapshot.status !== 'ready' || !owner || !gateway.verifyMembership) {
        setStatus('failed');
        return;
      }
      const selected = { orgId, spaceId: org.spaceId };
      setSelection(selected);
      setStatus('checking');
      const isCurrent = () => id === attempt.current && refusal('verifyMembership', selected) === null
        && sameMembershipSnapshot(snapshot, currentSnapshot(), orgId);
      const verified = await gateway.verifyMembership(org, owner, isCurrent).then(result => result.kind === 'ok', () => false);
      if (id !== attempt.current) return;
      if (!verified || !isCurrent()) {
        setStatus('failed');
        return;
      }
      shell.setCurrentOrgId(selectionFor(orgId, snapshot));
      shell.closePopover();
    },
    onRoster: roster ? (orgId) => {
      shell.closePopover();
      shell.navigate({ page: 'org', orgId, tab: 'members' });
    } : undefined,
    onManage: manage ? (orgId) => {
      shell.closePopover();
      shell.navigate({ page: 'org-manage', orgId });
    } : undefined,
    onJoinOrCreate: useJoinOrCreate(shell, 'org-join-dialog'),
  };
}

export function useAccountOrgLine(shell: OrgEntryShell): string | null {
  const { snapshot } = useOrgDomain();
  const { currentOrgId, setCurrentOrgId } = shell;
  const stale = currentOrgId !== null && snapshot.status === 'ready' && snapshot.orgs !== null
    && !snapshot.orgs.some((org) => org.id === currentOrgId);
  useEffect(() => {
    if (stale) setCurrentOrgId(null);
  }, [stale, setCurrentOrgId]);
  return accountOrgLine(snapshot, currentOrgId);
}

export interface ObjectOrgPillController {
  readonly model: ObjectOrgPillModel | null;
  readonly onOpen: (orgId: string) => void;
  readonly onJoinOrCreate?: () => void;
}

export function useObjectOrgPill(shell: OrgEntryShell, subject: ObjectPanelSubject): ObjectOrgPillController {
  const { snapshot } = useOrgDomain();
  return {
    model: objectOrgPillModel(subject, snapshot, shell.currentOrgId),
    onOpen: (orgId) => shell.navigate({ page: 'org', orgId }),
    onJoinOrCreate: useJoinOrCreate(shell),
  };
}

type JoinProgress =
  | { readonly kind: 'completed' }
  | { readonly kind: 'pending' }
  | { readonly kind: 'running'; readonly step: JoinStep }
  | { readonly kind: 'failed'; readonly step: JoinStep };

export interface OrgDialogOutcome {
  readonly tone: 'error' | 'unknown';
  readonly text: string;
  readonly next?: string;
  readonly reviewMembership?: boolean;
  /** The name whose create the next press repeats; the outcome is true only while the create field holds it. */
  readonly repeatName?: string;
}

const RECHECK_MEMBERSHIP = '待核实，成员资格可能已变更，请再次查询。';

type RequestContinuation =
  | { readonly kind: 'pending'; readonly address: string; readonly until: number; readonly requestId?: string }
  | { readonly kind: 'unknown'; readonly address: string; readonly text: string; readonly review?: MembershipReview };

export interface OrgDialogController {
  readonly modes: readonly OrgDialogMode[];
  readonly mode: OrgDialogMode;
  readonly draft: string;
  readonly fieldError: string | null;
  readonly busy: boolean;
  readonly progress: JoinProgress | null;
  readonly outcome: OrgDialogOutcome | null;
  readonly pending: { readonly remaining: number; readonly requestId?: string } | null;
  readonly requestUnknown: boolean;
  readonly requestOrgId: string | null;
  readonly existingMembership: string | null;
  readonly membershipConflict: boolean;
  readonly cooldown: number;
  readonly joined: OrgSummary | null;
  readonly inviteReview: string | null;
  readonly verifyInvite?: () => void;
  readonly onMode: (mode: OrgDialogMode) => void;
  readonly onDraft: (text: string) => void;
  readonly preview: InvitePreview | null;
  readonly accountName: string | null;
  readonly deviceReady: boolean;
  readonly deviceOnly: boolean;
  readonly verifiedInvite: boolean;
  readonly joinSlowWait: boolean;
  readonly inviteWaiting: boolean;
  /** What the dialog says while it waits; the default is the ordinary verification wait. */
  readonly inviteWaitText: string;
  readonly onStopWaiting: () => void;
  /** The signed-in account to confirm before a held link is used; null when no question is pending. */
  readonly confirmAccount: string | null;
  readonly onConfirmAccount: () => void;
  /** True while the dialog is open for a link held since before sign-in. */
  readonly held: boolean;
  readonly checking: boolean;
  readonly checkUnavailable: boolean;
  readonly onConfirm: () => void;
  readonly onSubmit: () => void;
  readonly onRecheck: () => void;
  readonly onClose: () => void;
}

/** A link held since before sign-in; taken once when the shown account is confirmed. */
export interface HeldInvitation {
  /** True while the session that may use the link is the signed-in one; the question is shown only then. */
  readonly ask: boolean;
  readonly markShown: () => void;
  readonly take: () => string | undefined;
}

export function useOrgDialog(
  shell: OrgEntryShell, accountName: string | null, deviceReady: boolean, initialMode: OrgDialogMode = 'create',
  held: HeldInvitation | undefined, accountOwner: string | null,
): OrgDialogController {
  const domain = useOrgDomain();
  const currentDomain = useRef(domain);
  useLayoutEffect(() => { currentDomain.current = domain; }, [domain]);
  const modes = useDialogModes();
  const [chosen, setChosen] = useState<OrgDialogMode>(initialMode);
  const [inviteReceipt, setInviteReceipt] = useState<OrgSummary | null>(null);
  const eligibility = useInviteEligibility(domain, inviteReceipt, accountOwner, deviceReady);
  const mode = inviteReceipt ? 'join' : modes.includes(chosen) ? chosen : modes[0] ?? 'create';
  const [draft, setDraft] = useState('');
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<JoinProgress | null>(null);
  const [otherOutcome, setOtherOutcome] = useState<OrgDialogOutcome | null>(null);
  const [heldOutcome, setHeldOutcome] = useState<OrgDialogOutcome | null>(null);
  const heldTab = held !== undefined && mode === 'join';
  const outcome = heldTab ? heldOutcome : otherOutcome;
  const setOutcome = heldTab ? setHeldOutcome : setOtherOutcome;
  const [continuation, setContinuation] = useState<RequestContinuation | null>(null);
  const requestRound = useRef(0);
  const requestAllowed = modes.includes('request');
  const requestScope = useRef({ accountOwner, deviceReady, requestAllowed, mode, domain });
  const [preview, setPreview] = useState<InvitePreview | null>(null);
  const [checking, setChecking] = useState(false);
  const [checkUnavailable, setCheckUnavailable] = useState(false);
  const [joinSlowWait, setJoinSlowWait] = useState(false);
  const [inviteWaiting, setInviteWaiting] = useState(false);
  const [inviteWaitText, setInviteWaitText] = useState<string>(ORG_COPY.inviteWait);
  const inviteAttempt = useRef<AbortController | null>(null);
  const round = useRef(0);
  const pending = mode === 'request' && continuation?.kind === 'pending' ? continuation : null;
  const unknownRequest = mode === 'request' && continuation?.kind === 'unknown' ? continuation : null;
  const canReview = !unknownRequest?.review || domain.refusal('verifyMembership', unknownRequest.review) === null;
  useLayoutEffect(() => {
    if (continuation?.kind !== 'unknown' || !continuation.review) return;
    if (!canReview || !currentReview(continuation.review, domain.snapshot, round.current)) {
      if (checking) {
        round.current++;
        setChecking(false);
      }
      setContinuation({ kind: 'unknown', address: continuation.address, text: RECHECK_MEMBERSHIP });
    }
  }, [continuation, domain.snapshot, mode, canReview, checking]);
  const [rateLimitUntil, setRateLimitUntil] = useState<number | null>(null);
  const [joinedResult, setJoined] = useState<OrgSummary | null>(null);
  const joined = mode === 'request' && joinedResult ? resolveRequestOrg(domain.snapshot, joinedResult)
    : domain.snapshot.orgs?.find((org) => org.spaceId === inviteReceipt?.spaceId && org.id === inviteReceipt?.id) ?? inviteReceipt;
  const requestOrgId = mode === 'request' && !busy && !joined ? parseOrgAddressInput(draft)?.orgId ?? null : null;
  const existingMembership = localMembership(domain.snapshot, requestOrgId);
  const pendingRemaining = useCountdown(pending?.until ?? null);
  const cooldown = useCountdown(rateLimitUntil);
  const inFlight = useRef(false);
  const createIntent = useRef<{ readonly name: string; readonly spaceId: string } | null>(null);
  const alive = useRef(true);
  useLayoutEffect(() => {
    if (mode !== 'request' || !joinedResult || joinedResult === joined) return;
    setJoined(joined);
    if (!joined) {
      setProgress(null);
      setOtherOutcome({ tone: 'error', text: ORG_COPY.requestUnconfirmed });
    }
  }, [mode, joinedResult, joined]);
  useLayoutEffect(() => {
    const previous = requestScope.current;
    requestScope.current = { accountOwner, deviceReady, requestAllowed, mode, domain };
    if (previous.accountOwner === accountOwner && previous.deviceReady === deviceReady
        && previous.requestAllowed === requestAllowed && previous.domain.gateway === domain.gateway) return;
    requestRound.current += 1;
    setContinuation(null);
    setRateLimitUntil(null);
    if (previous.mode !== 'request') return;
    round.current += 1;
    setChecking(false);
    if (!requestAllowed) setChosen(mode);
    inFlight.current = false;
    setBusy(false);
    setDraft('');
    setFieldError(null);
    setOtherOutcome(null);
    setProgress(null);
    setJoined(null);
  }, [accountOwner, deviceReady, requestAllowed, mode, domain]);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      inviteAttempt.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (mode !== 'join' || !busy || inviteWaiting) {
      setJoinSlowWait(false);
      return;
    }
    const timer = window.setTimeout(() => setJoinSlowWait(true), JOIN_SLOW_WAIT_MS);
    return () => window.clearTimeout(timer);
  }, [mode, busy, inviteWaiting]);

  const discard = useCallback(() => {
    round.current += 1;
    inviteAttempt.current?.abort();
    setInviteWaiting(false);
    setCheckUnavailable(false);
    setChecking(false);
    setPreview(null);
  }, []);
  const previousOwner = useRef(accountOwner);
  useLayoutEffect(() => {
    const changed = previousOwner.current !== accountOwner;
    previousOwner.current = accountOwner;
    if (mode !== 'join' || ((held !== undefined || inviteReceipt) && !changed)) return;
    discard();
    setDraft('');
    setFieldError(null);
    setOutcome(null);
    setProgress(null);
    setInviteReceipt(null);
  }, [domain.gateway, mode, accountOwner, inviteReceipt, discard]);
  useLayoutEffect(() => {
    if (mode !== 'join' || deviceReady) return;
    discard();
    if (inFlight.current) {
      setProgress(null);
      setOutcome({ tone: 'unknown', text: ORG_COPY.joinUnknown, reviewMembership: inviteAttempt.current !== null });
    }
  }, [mode, deviceReady, discard, setOutcome]);
  useEffect(() => {
    if (!preview) return;
    const timer = window.setTimeout(() => {
      discard();
      setOutcome({ tone: 'error', text: '核对已过期，请重新核对。' });
    }, Math.max(0, Math.min(2 ** 31 - 1, preview.expiresAtMs - Date.now())));
    return () => window.clearTimeout(timer);
  }, [preview, discard]);

  const check = async (link: string) => {
    const id = ++round.current;
    setChecking(true);
    setOutcome(null);
    setProgress(null);
    const unavailable = '暂时无法核对组织，请取消或稍后重新核对。';
    try {
      const result = await domain.labelled('核对组织').previewJoin?.(link);
      if (round.current !== id || !alive.current) return;
      if (result?.kind === 'ok' && result.value.expiresAtMs > Date.now()) {
        setPreview(result.value);
      } else {
        const unsupported = !result || result.kind === 'unavailable' ||
          (result.kind === 'failed' && result.code === 'SERVICE_UNAVAILABLE');
        setCheckUnavailable(unsupported);
        const known = result?.kind === 'failed' && !result.unknown && result.code ? JOIN_FAILURES[result.code] : undefined;
        setOutcome(known ? { tone: 'error', text: known.reason, next: known.next }
          : { tone: 'error', text: result?.kind === 'ok' ? '核对已过期，请重新核对。' : unavailable });
      }
    } catch {
      if (round.current === id && alive.current) setOutcome({ tone: 'error', text: unavailable });
    } finally {
      if (round.current === id && alive.current) setChecking(false);
    }
  };

  const closeDialog = useCallback((target: OrgSummary | null) => {
    if (target) shell.setCurrentOrgId(target.id);
    shell.closePopover();
    if (target || initialMode === 'join') domain.orgTrigger?.current?.focus({ preventScroll: true });
  }, [shell, domain.orgTrigger, initialMode]);

  const finish = useCallback((org: OrgSummary, verb: string, joining: boolean) => {
    shell.toast(`${verb} ${org.name} · OrgFS 空间已就绪`);
    if (!alive.current) return;
    if (joining) return closeDialog(org);
    shell.setCurrentOrgId(org.id);
    shell.closePopover();
    if (shell.route?.page !== 'group-new') shell.navigate({ page: 'org', orgId: org.id });
  }, [shell, closeDialog]);

  const settle = (result: OrgResult<OrgSummary>, verb: string, lastStep: JoinStep | null, verified: boolean): void => {
    if (result.kind === 'ok') {
      createIntent.current = null;
      finish(result.value, verb, lastStep !== null);
      return;
    }
    if (!alive.current) return;
    if (result.kind === 'unavailable') {
      setProgress(null);
      return;
    }
    if (result.kind === 'failed' && result.unknown) {
      setProgress(null);
      setOutcome(result.commitState === undefined
        ? { tone: 'unknown', text: result.message, reviewMembership: verified }
        : { tone: 'unknown', text: ORG_COPY.createToRepeat[result.commitState](ORG_COPY.createButton), next: result.message, repeatName: createIntent.current?.name ?? '' });
      return;
    }
    const known = result.kind === 'failed' && result.code
      ? (result.code === 'not-a-member' && result.reason === 'not-invited'
          ? JOIN_NOT_INVITED_FAILURE
          : result.code === 'unavailable' && result.reason === 'holder-not-ready'
            ? JOIN_HOLDER_NOT_READY_FAILURE
            : JOIN_FAILURES[result.code])
      : undefined;
    const text = result.message ?? ORG_COPY.unknown;
    if (lastStep !== null && known) {
      setProgress(null);
      setOutcome({ tone: 'error', text: known.reason, next: known.next });
      return;
    }
    setProgress(null);
    setOutcome({ tone: 'error', text });
  };

  const run = async (verb: string, write: (onStep: (step: JoinStep) => void) => Promise<OrgResult<OrgSummary>>, kind: 'create' | 'confirm' | 'verified') => {
    const joining = kind !== 'create';
    inFlight.current = true;
    setBusy(true);
    setOutcome(null);
    const id = round.current;
    setProgress(joining ? { kind: 'pending' } : null);
    let lastStep: JoinStep = 'connect';
    try {
      const result = await write((step) => {
        lastStep = step;
        if (alive.current && round.current === id) setProgress({ kind: 'running', step });
      });
      if (joining && (round.current !== id || !alive.current)) return;
      if (joining && result.kind === 'ok'
        && (kind === 'verified' || !resolveRequestOrg(currentDomain.current.currentSnapshot(), result.value))) {
        setInviteReceipt(result.value);
        setProgress(null);
        return;
      }
      settle(result, verb, joining ? lastStep : null, kind === 'verified');
    } catch {
      if (alive.current && (!joining || round.current === id)) {
        setProgress(null);
        setOutcome({ tone: 'unknown', text: joining ? ORG_COPY.joinUnknown : ORG_COPY.createUnknown, reviewMembership: kind === 'verified' });
      }
    } finally {
      inFlight.current = false;
      if (alive.current) setBusy(false);
    }
  };

  const submitVerified = (link: string) => {
    const controller = new AbortController();
    inviteAttempt.current = controller;
    let deadline = Date.now() + INVITE_WAIT_MS;
    let awaitedEarlier = false;
    let mayChangeId = false;
    setDraft('');
    void run('已加入组织', async (onStep) => {
      let requestId: string | undefined;
      try {
        while (!controller.signal.aborted && Date.now() < deadline) {
          const current = currentDomain.current;
          if (requestId && (current.snapshot.status === 'unwired' || current.refusal('joinByLink'))) break;
          const result = await current.labelled(ORG_COPY.joinOrg).joinByLink(link, onStep);
          if (result.kind !== 'failed' || result.unknown || result.code !== 'REQUEST_PENDING') return result;
          const delay = result.earlierRequest && result.retryAfterMs
            ? Math.min(result.retryAfterMs, INVITE_EARLIER_WAIT_MAX_MS) : result.retryAfterMs;
          if (result.earlierRequest) {
            if (awaitedEarlier || !delay) break;
            awaitedEarlier = true;
            deadline = Math.max(deadline, Date.now() + INVITE_FOLLOW_UP_MS) + delay;
            mayChangeId = true;
          }
          const remaining = deadline - Date.now();
          requestId ??= result.requestId;
          const changed = requestId !== result.requestId;
          if (!requestId || (changed && !mayChangeId) || !delay || remaining <= 0 || controller.signal.aborted) break;
          if (changed) {
            requestId = result.requestId;
            mayChangeId = false;
          }
          setInviteWaitText(result.earlierRequest ? ORG_COPY.inviteEarlierRequest : ORG_COPY.inviteWait);
          setInviteWaiting(true);
          await waitForInvite(Math.min(delay, remaining), controller.signal);
          if (controller.signal.aborted || Date.now() >= deadline) break;
          setInviteWaiting(false);
        }
        return { kind: 'failed', unknown: true, message: ORG_COPY.invitePendingStopped };
      } finally {
        if (inviteAttempt.current === controller) {
          inviteAttempt.current = null;
          if (alive.current) setInviteWaiting(false);
        }
      }
    }, 'verified');
  };

  const heldAccount = held?.ask && heldTab && accountOwner && accountName && !busy && joined === null ? accountName : null;
  const markShown = held?.markShown;
  useLayoutEffect(() => {
    if (heldAccount !== null) markShown?.();
  }, [heldAccount, markShown]);

  const readRequest = async () => {
    if (!unknownRequest || !accountOwner || !deviceReady || checking || inFlight.current) return;
    const request = { kind: 'unknown', address: unknownRequest.address } as const;
    if (!domain.guard('再次查询', 'verifyMembership')) {
      setContinuation({ ...request, text: RECHECK_MEMBERSHIP });
      return;
    }
    const target = parseOrgAddressInput(unknownRequest.address)?.orgId;
    if (!target || !domain.gateway.verifyMembership) return;
    const id = ++round.current;
    const review = { orgId: `group-${target}`, spaceId: target, snapshot: domain.currentSnapshot(), round: id };
    const isCurrent = () => alive.current && currentReview(review, domain.currentSnapshot(), round.current)
      && domain.refusal('verifyMembership', review) === null;
    setContinuation({ ...request, review, text: '待核实，正在核对成员资格。' });
    setChecking(true);
    try {
      const result = await domain.gateway.verifyMembership({ requestedSpaceId: target }, accountOwner, isCurrent);
      if (!alive.current || round.current !== id) return;
      if (!isCurrent() || review.snapshot.status === 'loading') {
        setContinuation({ ...request, text: RECHECK_MEMBERSHIP });
      } else if (result.kind === 'ok') {
        setContinuation({ ...request, review, text: '已核实当前成员资格，原申请结果仍未知。' });
      } else {
        setContinuation({ ...request, text: result.kind === 'failed' ? '待核实，' + result.message : '待核实，暂时无法核对成员资格。' });
      }
    } catch {
      if (alive.current && round.current === id) setContinuation({ ...request, text: '待核实，请稍后再次查询。' });
    } finally {
      if (alive.current && round.current === id) setChecking(false);
    }
  };

  const submitRequest = async (address: string) => {
    const requestJoin = domain.labelled(ORG_COPY.requestJoin).requestJoin;
    if (!requestJoin || !accountOwner || !accountName || !deviceReady || inFlight.current ||
        checking || unknownRequest || joined || existingMembership ||
        (pending?.until ?? 0) > Date.now() || (rateLimitUntil ?? 0) > Date.now()) return;
    const normalizedAddress = normalizeOrgAddressInput(address);
    if (normalizedAddress === null) {
      setFieldError(validateOrgAddress(address));
      return;
    }
    if (localMembership(domain.currentSnapshot(), parseOrgAddressInput(normalizedAddress)?.orgId ?? null)) return;
    if (!domain.guard(ORG_COPY.requestJoin, 'requestJoin')) return;
    const id = ++requestRound.current;
    const current = () => alive.current && requestRound.current === id;
    const permitted = () => current() && requestScope.current.domain.refusal('requestJoin') === null;
    setFieldError(null);
    inFlight.current = true;
    setBusy(true);
    setOutcome(null);
    setContinuation(null);
    setProgress({ kind: 'pending' });
    const trimmedAddress = normalizedAddress;
    try {
      const result = await requestJoin(trimmedAddress, (step) => {
        if (permitted()) setProgress({ kind: 'running', step });
      });
      if (!permitted()) return;
      if (result.kind === 'ok') {
        setDraft('');
        setJoined(result.value);
        setProgress({ kind: 'completed' });
        return;
      }
      setProgress(null);
      if (result.kind === 'unavailable') return;
      if (result.kind === 'failed') {
        if (result.unknown) {
          setContinuation({ kind: 'unknown', address: trimmedAddress, text: result.message });
          return;
        }
        if (result.code === 'REQUEST_PENDING') {
          if (!result.requestId || !result.retryAfterMs || result.retryAfterMs < 0 || (pending && result.requestId !== pending.requestId)) {
            setContinuation({ kind: 'unknown', address: trimmedAddress, text: '待核实，无法确认是同一份申请，请先核对成员资格。' });
            return;
          }
          setContinuation({
            kind: 'pending', address: trimmedAddress, until: Date.now() + result.retryAfterMs, requestId: result.requestId,
          });
          return;
        }
        if (result.code === 'RATE_LIMITED') {
          setRateLimitUntil(Date.now() + (result.retryAfterMs ?? 0));
        }
        const known = result.code === 'unavailable' && result.reason === 'holder-not-ready'
          ? JOIN_HOLDER_NOT_READY_FAILURE
          : result.code ? ORG_REQUEST_FAILURES[result.code] : undefined;
        setOutcome({ tone: 'error', text: ORG_COPY.requestFailed(known?.reason ?? result.message), next: known?.next });
        return;
      }
      if (result.kind === 'skipped') setDraft('');
      setOutcome({ tone: 'error', text: result.message ?? ORG_COPY.unknown });
    } catch {
      if (permitted()) {
        setProgress(null);
        setContinuation({ kind: 'unknown', address: trimmedAddress, text: ORG_COPY.requestUnknown });
      }
    } finally {
      if (current()) {
        inFlight.current = false;
        setBusy(false);
      }
    }
  };

  const reviewMembership = async () => {
    if (busy || checking || (!joined?.namePending && !outcome?.reviewMembership)) return;
    const label = joined ? '重新读取组织名称' : '核对组织列表';
    if (!domain.guard(label, 'refresh')) return;
    const id = round.current;
    setChecking(true);
    try {
      if (joined) {
        setOutcome(null);
        const result = await domain.labelled(label).refresh(joined.id, { receipt: joined });
        if (alive.current && round.current === id && result.kind === 'failed') {
          setOutcome({ tone: 'error', text: '读取组织名称失败，请稍后重试。' });
        }
        return;
      }
      if (!outcome?.reviewMembership) return;
      const result = await domain.gateway.refresh(null, { listOnly: true });
      if (!alive.current || round.current !== id) return;
      if (result.kind !== 'ok' || !domain.currentSnapshot().orgs?.length) {
        setOutcome({ ...outcome, next: result.kind === 'ok' ? '组织列表为空，请稍后再次核对。' : '读取组织列表失败，请稍后再次核对。' });
        return;
      }
      if (domain.membershipReview) domain.membershipReview.current = accountOwner;
      shell.closePopover();
      shell.openPopover('org-switcher');
    } finally {
      if (alive.current && round.current === id) setChecking(false);
    }
  };

  const onSubmit = () => {
    if (inFlight.current || joined || checking || preview || checkUnavailable || (mode === 'join' && !deviceReady)) return;
    if (mode === 'request') {
      if (!unknownRequest) void submitRequest(draft);
      return;
    }
    const invalid = mode === 'create' ? validateOrgName(draft) : validateInviteLink(draft);
    setFieldError(invalid);
    if (invalid) return;
    const value = draft.trim();
    if (mode === 'create') {
      const intent = createIntent.current?.name === value
        ? createIntent.current
        : { name: value, spaceId: globalThis.crypto.randomUUID() };
      createIntent.current = intent;
      void run('已创建组织', () => domain.labelled(ORG_COPY.createButton).createOrg(value, undefined, intent.spaceId), 'create');
    } else if (!accountOwner || !accountName) {
      setOutcome({ tone: 'error', text: '无法核对当前账号，请取消并检查登录状态。' });
    } else if (invitationVersion(value) === 'v4') {
      if (domain.guard(ORG_COPY.joinOrg, 'joinByLink')) submitVerified(value);
    } else if (domain.guard('核对组织', 'previewJoin')) {
      void check(value);
    }
  };

  const outcomeHolds = outcome?.repeatName === undefined || (mode === 'create' && outcome.repeatName === draft.trim());

  return {
    modes,
    mode,
    draft,
    fieldError,
    busy,
    progress,
    outcome: unknownRequest ? { tone: 'unknown', text: unknownRequest.text } : outcomeHolds ? outcome : null,
    pending: pending ? { remaining: pendingRemaining, requestId: pending.requestId } : null,
    requestUnknown: unknownRequest !== null,
    requestOrgId,
    existingMembership: unknownRequest ? null : existingMembership?.name ?? null,
    membershipConflict: !unknownRequest && existingMembership?.name === null,
    cooldown: mode === 'request' ? cooldown : 0,
    joined,
    inviteReview: eligibility.notice,
    verifyInvite: eligibility.verify,
    onMode: (next) => {
      if (busy || joined || next === mode) return;
      discard();
      setChosen(next);
      setDraft(next === 'request' ? continuation?.address ?? '' : '');
      setFieldError(null);
      setOtherOutcome(null);
      setProgress(null);
    },
    onDraft: (text) => {
      if (mode === 'join') {
        discard();
        setOutcome(null);
      }
      setDraft(text);
      setFieldError(null);
      if (mode === 'request' && !cooldown) setOutcome(null);
      if (mode === 'request' && continuation && normalizeOrgAddressInput(text) !== continuation.address) {
        discard();
        setContinuation(null);
      }
    },
    preview,
    accountName: mode === 'request' && !accountOwner ? null : accountName,
    deviceReady,
    deviceOnly: preview !== null && invitationVersion(draft) === 'v3',
    verifiedInvite: mode === 'join' && invitationVersion(draft) === 'v4',
    joinSlowWait,
    inviteWaiting,
    inviteWaitText: inviteWaiting ? inviteWaitText : ORG_COPY.inviteWait,
    onStopWaiting: () => inviteAttempt.current?.abort(),
    confirmAccount: heldAccount,
    held: held !== undefined,
    onConfirmAccount: () => {
      if (!held || !heldAccount || !deviceReady || inFlight.current || !domain.guard(ORG_COPY.joinOrg, 'joinByLink')) return;
      const link = held.take();
      if (link) submitVerified(link);
    },
    checking,
    checkUnavailable,
    onConfirm: () => {
      if (!preview || !accountOwner || !accountName || !deviceReady || inFlight.current || mode !== 'join') return;
      discard();
      if (!domain.guard('确认加入', 'confirmJoin')) return;
      const confirm = domain.labelled('确认加入').confirmJoin;
      if (!confirm || preview.expiresAtMs <= Date.now()) {
        setOutcome({ tone: 'error', text: '核对已失效，请重新核对。' });
        return;
      }
      setDraft('');
      void run('已加入组织', (onStep) => confirm(preview, onStep), 'confirm');
    },
    onSubmit,
    onRecheck: () => {
      if (unknownRequest) void readRequest();
      else if (pending) void submitRequest(pending.address);
      else if (mode === 'join') void reviewMembership();
    },
    onClose: () => {
      discard();
      requestRound.current += 1;
      if (inviteReceipt) return closeDialog(eligibility.canSwitch() ? joined : null);
      if (mode !== 'request' || !joined) return closeDialog(joined);
      closeDialog(domain.refusal('requestJoin') ? null : resolveRequestOrg(domain.currentSnapshot(), joined));
    },
  };
}
