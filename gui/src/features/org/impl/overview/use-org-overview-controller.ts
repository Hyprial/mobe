/*
 * Decision record (GUI rework P3 layer B, 2026-12-09; P3-plan §1.3, §1.6, §2.2, F §8.10):
 * - The viewed organisation is the route's `orgId`, else the shell's current organisation resolved against the
 *   snapshot. Viewing an organisation does not change the shell's current one; only the switcher does.
 * - Detail requests are scoped to the gateway and listed selection. Returning to an organisation without a
 *   cached detail starts a new read, and superseded failures are ignored. A list error retries the list; a
 *   detail-only error retries that organisation.
 * - The tab lives in the route, so back and forward move between tabs and the plus menu can open 邀请 directly.
 *   Changing tab keeps the route's `orgId` as it was: a page opened without one keeps following the current org.
 * - Navigation targets are routes only: 发消息 hands `{page:'chat', targetUri}` to the chat slice (v2 §8.1), which
 *   resolves or starts the conversation, and is offered only while the chat page is available. 编辑组织 opens
 *   `org-manage` for an owner while that page is available.
 * - Avatars come from the shared loader through the route's ports; no `avatar.*` request is made here.
 * - #1281 Only visible chat entry points recheck a lagging roster. A fresh identity never opens chat by itself.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { useNotifyUnavailable } from '../../../../components/notifications';
import { isCanonicalUserUri } from '../../../../lib/user-address';
import { avatarKey, useAvatars, type AvatarKey, type AvatarPorts, type ResolvedAvatar } from '../../../avatar';
import { useOrgDomain } from '../domain/context';
import { membershipRevoked } from '../domain/roster/access';
import { useVisibleRoster } from '../domain/roster/use-visible-roster';
import { resolveViewedOrgId } from '../domain/selectors';
import { useJoinOrCreate, type OrgEntryShell } from '../entry/use-org-entry-controller';
import type { OrgManageTab, OrgTab } from '../../../../state/routes';
import { orgOverviewModel, type OrgOverviewModel } from './org-overview-view-model';

export interface OrgOverviewRoute {
  readonly orgId?: string;
  readonly tab?: OrgTab;
}

export interface OrgPageAccess {
  readonly chat: boolean;
  readonly manage: boolean;
  readonly toolbarInviteOrgId?: string;
}

export interface OrgOverviewController {
  readonly checking?: boolean;
  readonly model: OrgOverviewModel;
  readonly avatars: ReadonlyMap<AvatarKey, ResolvedAvatar>;
  readonly currentOrgId: string | null;
  readonly onTab: (tab: OrgTab) => void;
  readonly onInvite?: () => void;
  readonly onManage?: () => void;
  readonly onManageRequests?: () => void;
  readonly onMessage?: (targetUri: string | undefined) => void;
  readonly onOpenOrg: (orgId: string, tab?: OrgTab) => void;
  readonly onJoinOrCreate?: () => void;
  readonly onRequestJoin?: () => void;
  readonly identityRetry: 'idle' | 'pending' | 'done';
  readonly identityIssue?: string;
  readonly detailMembersStatus?: 'loading' | 'ready' | 'error';
  readonly onRetry: () => void;
}

export function personAvatarKey(owner: string): AvatarKey {
  return avatarKey({ kind: 'user', owner });
}

export function agentAvatarKey(agentId: string): AvatarKey {
  return avatarKey({ kind: 'agent', agentId });
}

export interface ViewedOrgDetail {
  readonly checking: boolean;
  readonly retryState: OrgOverviewController['identityRetry'];
  readonly viewedId: string | null;
  readonly detailError: string | null;
  readonly detailMembersStatus?: 'loading' | 'ready' | 'error';
  readonly membersReadStatus: 'loading' | 'ready' | 'error';
  readonly readToken: number;
  readonly isCurrentRead: (token: number) => boolean;
  readonly retry: () => void;
}

export function useViewedOrgDetail(
  shell: Pick<OrgEntryShell, 'currentOrgId'>,
  routeOrgId: string | undefined,
  tab?: OrgTab | OrgManageTab | 'contacts',
  navigationInstance?: number,
): ViewedOrgDetail {
  const { snapshot, gateway } = useOrgDomain();
  const viewedId = routeOrgId ?? resolveViewedOrgId(shell.currentOrgId, snapshot);
  const listed = viewedId !== null && snapshot.orgs?.some((org) => org.id === viewedId) === true;
  const loaded = viewedId !== null && snapshot.details[viewedId] !== undefined;
  const scope = useMemo(() => ({ gateway, viewedId, listed, navigationInstance }), [gateway, listed, navigationInstance, viewedId]);
  const request = useRef<{ readonly scope: typeof scope } | null>(null);
  const visit = useRef<{ scope: typeof scope; tab: typeof tab } | null>(null);
  const [manualRead, setManualRead] = useState<{ scope: typeof scope; pending: boolean } | null>(null);
  const checking = useVisibleRoster(viewedId, listed && !(manualRead?.scope === scope && manualRead.pending));
  const [failure, setFailure] = useState<{ readonly scope: typeof scope; readonly message: string } | null>(null);
  const [membersRead, setMembersRead] = useState<{ readonly scope: typeof scope; readonly status: ViewedOrgDetail['membersReadStatus'] }>({ scope, status: 'loading' });
  const readToken = useRef(0);
  const detailMembersStatus = viewedId === null ? undefined : snapshot.details[viewedId]?.membersStatus;

  useEffect(() => () => {
    request.current = null;
  }, [scope]);

  useEffect(() => {
    if (visit.current?.scope === scope && visit.current.tab === tab) return;
    if (listed && loaded && snapshot.status === 'loading') return;
    const firstListing = visit.current?.scope.gateway === gateway && !visit.current.scope.listed;
    visit.current = { scope, tab };
    setMembersRead({ scope, status: 'loading' });
    if (!listed || !loaded || viewedId === null || snapshot.status !== 'ready') return;
    const tabName = tab as string | undefined;
    if (tabName !== 'overview' && tabName !== 'members' && tabName !== 'machines' && tabName !== 'roster' && tabName !== 'contacts') return;
    if (tabName === 'contacts' && firstListing) return;
    const refresh = gateway.refreshShared
      ? gateway.refreshShared(viewedId)
      : gateway.refresh(viewedId, { requireApplied: true });
    void refresh.then(result => {
      if (visit.current?.scope === scope) setMembersRead({ scope, status: result.kind === 'ok' ? 'ready' : 'error' });
    });
  }, [gateway, listed, loaded, scope, snapshot.status, tab, viewedId]);

  const load = (orgId: string, manual = false) => {
    if (manual) setManualRead({ scope, pending: true });
    const attempt = { scope };
    request.current = attempt;
    setFailure(null);
    setMembersRead({ scope, status: 'loading' });
    const finish = (message: string | undefined, success: boolean) => {
      if (request.current !== attempt) return;
      if (manual) setManualRead({ scope, pending: false });
      if (message) setFailure({ scope, message });
      setMembersRead({ scope, status: success ? 'ready' : 'error' });
    };
    void gateway.loadOrgDetail(orgId, { requireApplied: true }).then(
      result => finish(result.kind === 'failed' ? result.message : result.kind === 'unavailable' ? '未读到组织详情，请重新读取。' : undefined, result.kind === 'ok'),
      () => finish('未能读取组织详情。请稍后重试。', false),
    );
  };
  useEffect(() => {
    if (!listed || loaded || snapshot.status !== 'ready' || viewedId === null || request.current?.scope === scope) return;
    load(viewedId);
  });

  return {
    checking,
    viewedId,
    retryState: manualRead?.scope !== scope ? 'idle' : manualRead.pending ? 'pending' : 'done',
    detailError: failure?.scope === scope ? failure.message : null,
    detailMembersStatus,
    membersReadStatus: membersRead.scope === scope ? membersRead.status : 'loading',
    readToken: readToken.current,
    isCurrentRead: (token) => token === readToken.current,
    retry: () => {
      readToken.current += 1;
      if (snapshot.status === 'loading' || checking) return;
      if (snapshot.status === 'error' || !listed || viewedId === null || membershipRevoked(snapshot.details[viewedId])) {
        setMembersRead({ scope, status: 'loading' });
        const refreshResult = listed && viewedId !== null
          ? gateway.refresh(viewedId, { requireApplied: true })
          : gateway.refresh(null);
        void refreshResult.then(result => {
          if (visit.current?.scope === scope) setMembersRead({ scope, status: result.kind === 'ok' ? 'ready' : 'error' });
        });
        return;
      }
      if (manualRead?.scope !== scope || !manualRead.pending) load(viewedId, true);
    },
  };
}

export function useMemberChat(shell: OrgEntryShell, viewed: ViewedOrgDetail, visible: boolean) {
  const { viewedId, retry, detailError } = viewed;
  const { snapshot, gateway } = useOrgDomain();
  const unavailable = useNotifyUnavailable();
  const live = useRef({ snapshot, viewedId, detailError, retryState: viewed.retryState, readToken: viewed.readToken });
  live.current = { snapshot, viewedId, detailError, retryState: viewed.retryState, readToken: viewed.readToken };
  const pending = visible && viewedId && !detailError && snapshot.status === 'ready' && viewed.retryState !== 'pending'
    ? snapshot.details[viewedId]?.pendingRoster : undefined;
  useEffect(() => {
    if (!pending || !viewedId) return;
    const controller = new AbortController();
    const delays = [1_000, 5_000, 15_000, 40_000];
    let timer: ReturnType<typeof setTimeout>;
    const schedule = () => {
      const delay = delays.shift();
      if (controller.signal.aborted || delay === undefined) return;
      timer = setTimeout(() => {
        void gateway.loadOrgDetail(viewedId, { roster: pending, signal: controller.signal }).then(result => {
          if (result.kind === 'ok') schedule();
        });
      }, delay);
    };
    schedule();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [gateway, pending, viewedId]);

  return (targetUri: string | undefined, expectedReadToken = live.current.readToken) => {
    const current = live.current;
    if (!current.viewedId || current.detailError
      || current.retryState === 'pending' || !viewed.isCurrentRead(expectedReadToken)
      || gateway.isDetailReadPending?.(current.viewedId)
      || !isCanonicalUserUri(targetUri)) {
      unavailable('成员私聊');
      retry();
      return;
    }
    shell.navigate({ page: 'chat', targetUri, orgId: viewedId ?? undefined });
  };
}

export function useOrgOverview(
  shell: OrgEntryShell,
  route: OrgOverviewRoute,
  access: OrgPageAccess,
  avatarPorts: AvatarPorts | undefined,
  navigationInstance?: number,
): OrgOverviewController {
  const domain = useOrgDomain();
  const { snapshot } = domain;
  const viewed = useViewedOrgDetail(shell, route.orgId, route.tab ?? 'overview', navigationInstance);
  const { viewedId, detailError, retry } = viewed;

  const model = orgOverviewModel({
    snapshot,
    viewedId,
    requestedTab: route.tab,
    detailError,
    inviteOffered: domain.refusal('createInvite') === null,
    membersRefused: domain.tabRefusal('members') !== null,
    filesRefused: domain.tabRefusal('files') !== null,
    membersReadStatus: viewed.membersReadStatus,
  });
  const openMemberChat = useMemberChat(shell, viewed, access.chat && (model.tab === 'overview' || model.tab === 'members'));
  const keys = [
    ...(model.people ?? []).map((person) => personAvatarKey(person.owner)),
    ...(model.agents ?? []).map((agent) => agentAvatarKey(agent.id)),
  ];
  const avatars = useAvatars(avatarPorts, keys);
  const joinOrCreate = useJoinOrCreate(shell);
  const pinned = route.orgId === undefined ? {} : { orgId: route.orgId };
  const invitedFromToolbar = route.orgId === undefined && access.toolbarInviteOrgId === viewedId;
  const owner = !viewed.checking && model.org?.owner === true;
  const onManage = owner && access.manage && model.org
    ? () => shell.navigate({ page: 'org-manage', orgId: model.org!.id })
    : undefined;

  return {
    checking: viewed.checking,
    model,
    avatars,
    currentOrgId: shell.currentOrgId,
    onTab: (tab) => shell.navigate({ page: 'org', ...pinned, tab }),
    onInvite: owner && model.invite === 'owner' && !invitedFromToolbar
      ? () => shell.navigate({ page: 'org', ...pinned, tab: 'invites' })
      : undefined,
    onManage,
    onManageRequests: domain.gateway.getOrgAddress && domain.gateway.setRequestPolicy
      && !domain.refusal('getOrgAddress') && !domain.refusal('setRequestPolicy') ? onManage : undefined,
    onMessage: access.chat ? (targetUri) => {
      if (targetUri?.startsWith('agent:')) shell.navigate({ page: 'chat', targetUri });
      else openMemberChat(targetUri);
    } : undefined,
    onOpenOrg: (orgId, tab) => shell.navigate(tab === undefined ? { page: 'org', orgId } : { page: 'org', orgId, tab }),
    onJoinOrCreate: joinOrCreate,
    onRequestJoin: domain.gateway.requestJoin && domain.refusal('requestJoin') === null
      ? () => shell.openPopover('org-request-dialog')
      : undefined,
    identityRetry: viewed.retryState,
    identityIssue: detailError ?? (viewedId ? snapshot.details[viewedId]?.identityIssue : undefined),
    detailMembersStatus: viewed.detailMembersStatus,
    onRetry: retry,
  };
}
