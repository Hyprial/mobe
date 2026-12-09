/*
 * Decision record (GUI rework P3 layer A, 2026-12-09; P3-plan §1.1, §1.2, §1.7):
 * - The controllers take the shell as a narrow interface (`OrgEntryShell`); the feature never imports `app/`.
 * - P3 is the only writer of the shell's `currentOrgId`: a switcher row, a created or joined organisation, and
 *   the reconcile effect that writes null once a ready list no longer has the viewed organisation. The reconcile
 *   effect lives in `useAccountOrgLine` because the shell calls that slot on every render, on every width.
 * - Actions go through the domain's reporting gateway, so a refused method notifies once, by the gateway. A mode
 *   whose method the catalogue refuses is not offered; with neither mode the join-or-create entries are absent.
 *   The gateway is labelled with the pressed control (创建组织, 加入组织), so an unavailable toast names it.
 * - A join link is a credential: it lives only in this dialog's state, is trimmed and handed to `org.join` as is,
 *   is kept as the draft after a failure so the user can correct it, and is never written to a URL, storage or a
 *   log. An `inFlight` ref blocks a second submit before React re-renders the busy button.
 * - The daemon reports join steps only after `org.join` returns; while the request is in flight every step is
 *   pending. A known failure marks the last reported step failed with the `JOIN_FAILURES` reason and next step;
 *   an unknown result shows no step and offers no retry. A create that did not publish is a failure.
 * - After a success the dialog toasts, writes the new id, closes and opens the organisation's page. If the
 *   dialog was closed meanwhile, only the toast is shown: nothing navigates under the user.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { useOrgDomain } from '../domain/context';
import { JOIN_FAILURES, ORG_COPY } from '../domain/copy';
import type { JoinStep, OrgResult, OrgSummary } from '../domain/types';
import { validateInviteLink, validateOrgName } from '../domain/validation';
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
  readonly currentOrgId: string | null;
  readonly setCurrentOrgId: (orgId: string | null) => void;
  readonly popover: ShellPopover | null;
  readonly openPopover: (popover: ShellPopover) => void;
  readonly closePopover: () => void;
  readonly navigate: (route: GuiRoute) => void;
  readonly toast: (message: string) => void;
}

export type OrgDialogMode = 'create' | 'join';

function useDialogModes(): readonly OrgDialogMode[] {
  const domain = useOrgDomain();
  const modes: OrgDialogMode[] = [];
  if (domain.refusal('createOrg') === null) modes.push('create');
  if (domain.refusal('joinByLink') === null) modes.push('join');
  return modes;
}

export function useJoinOrCreate(shell: OrgEntryShell): (() => void) | undefined {
  const modes = useDialogModes();
  return modes.length > 0 ? () => shell.openPopover('org-dialog') : undefined;
}

export interface OrgPillController {
  readonly model: OrgPillModel;
  readonly expanded: boolean;
  readonly onToggle: () => void;
  readonly onJoinOrCreate?: () => void;
  readonly onRetry: () => void;
}

export function useOrgPill(shell: OrgEntryShell): OrgPillController {
  const domain = useOrgDomain();
  const expanded = shell.popover === 'org-switcher';
  return {
    model: orgPillModel(domain.snapshot, shell.currentOrgId),
    expanded,
    onToggle: () => (expanded ? shell.closePopover() : shell.openPopover('org-switcher')),
    onJoinOrCreate: useJoinOrCreate(shell),
    onRetry: () => void domain.gateway.refresh(null),
  };
}

export interface OrgSwitcherController {
  readonly rows: readonly OrgSwitcherRow[];
  readonly onSelect: (orgId: string) => void;
  readonly onManage?: (orgId: string) => void;
  readonly onJoinOrCreate?: () => void;
}

export function useOrgSwitcher(shell: OrgEntryShell, manage: boolean): OrgSwitcherController {
  const { snapshot } = useOrgDomain();
  return {
    rows: orgSwitcherRows(snapshot, shell.currentOrgId),
    onSelect: (orgId) => {
      shell.setCurrentOrgId(selectionFor(orgId, snapshot));
      shell.closePopover();
    },
    onManage: manage ? (orgId) => {
      shell.closePopover();
      shell.navigate({ page: 'org-manage', orgId });
    } : undefined,
    onJoinOrCreate: useJoinOrCreate(shell),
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
  | { readonly kind: 'pending' }
  | { readonly kind: 'running'; readonly step: JoinStep }
  | { readonly kind: 'failed'; readonly step: JoinStep };

export interface OrgDialogOutcome {
  readonly tone: 'error' | 'unknown';
  readonly text: string;
  readonly next?: string;
}

export interface OrgDialogController {
  readonly modes: readonly OrgDialogMode[];
  readonly mode: OrgDialogMode;
  readonly draft: string;
  readonly fieldError: string | null;
  readonly busy: boolean;
  readonly progress: JoinProgress | null;
  readonly outcome: OrgDialogOutcome | null;
  readonly onMode: (mode: OrgDialogMode) => void;
  readonly onDraft: (text: string) => void;
  readonly onSubmit: () => void;
  readonly onClose: () => void;
}

export function useOrgDialog(shell: OrgEntryShell): OrgDialogController {
  const domain = useOrgDomain();
  const modes = useDialogModes();
  const [chosen, setChosen] = useState<OrgDialogMode | null>(null);
  const mode = chosen !== null && modes.includes(chosen) ? chosen : modes[0] ?? 'create';
  const [draft, setDraft] = useState('');
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<JoinProgress | null>(null);
  const [outcome, setOutcome] = useState<OrgDialogOutcome | null>(null);
  const inFlight = useRef(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const finish = useCallback((org: OrgSummary, verb: string) => {
    shell.toast(`${verb} ${org.name} · OrgFS 空间已就绪`);
    if (!alive.current) return;
    shell.setCurrentOrgId(org.id);
    shell.closePopover();
    shell.navigate({ page: 'org', orgId: org.id });
  }, [shell]);

  const settle = (result: OrgResult<OrgSummary>, verb: string, lastStep: JoinStep | null): void => {
    if (result.kind === 'ok') {
      finish(result.value, verb);
      return;
    }
    if (!alive.current) return;
    if (result.kind === 'unavailable') {
      setProgress(null);
      return;
    }
    if (result.kind === 'failed' && result.unknown) {
      setProgress(null);
      setOutcome({ tone: 'unknown', text: result.message });
      return;
    }
    const known = result.kind === 'failed' && result.code ? JOIN_FAILURES[result.code] : undefined;
    const text = result.message ?? ORG_COPY.unknown;
    if (lastStep !== null && known) {
      setProgress({ kind: 'failed', step: lastStep });
      setOutcome({ tone: 'error', text: known.reason, next: known.next });
      return;
    }
    setProgress(null);
    setOutcome({ tone: 'error', text });
  };

  const run = async (verb: string, write: (onStep: (step: JoinStep) => void) => Promise<OrgResult<OrgSummary>>, joining: boolean) => {
    inFlight.current = true;
    setBusy(true);
    setOutcome(null);
    setProgress(joining ? { kind: 'pending' } : null);
    let lastStep: JoinStep = 'connect';
    try {
      const result = await write((step) => {
        lastStep = step;
        if (alive.current) setProgress({ kind: 'running', step });
      });
      settle(result, verb, joining ? lastStep : null);
    } catch {
      if (alive.current) {
        setProgress(null);
        setOutcome({ tone: 'unknown', text: joining ? ORG_COPY.joinUnknown : ORG_COPY.createUnknown });
      }
    } finally {
      inFlight.current = false;
      if (alive.current) setBusy(false);
    }
  };

  const onSubmit = () => {
    if (inFlight.current) return;
    const invalid = mode === 'create' ? validateOrgName(draft) : validateInviteLink(draft);
    setFieldError(invalid);
    if (invalid) return;
    const value = draft.trim();
    if (mode === 'create') {
      void run('已创建组织', () => domain.labelled('创建组织').createOrg(value), false);
    } else {
      void run('已加入组织', (onStep) => domain.labelled('加入组织').joinByLink(value, onStep), true);
    }
  };

  return {
    modes,
    mode,
    draft,
    fieldError,
    busy,
    progress,
    outcome,
    onMode: (next) => {
      if (busy || next === mode) return;
      setChosen(next);
      setDraft('');
      setFieldError(null);
      setOutcome(null);
      setProgress(null);
    },
    onDraft: (text) => {
      setDraft(text);
      setFieldError(null);
    },
    onSubmit,
    onClose: shell.closePopover,
  };
}
