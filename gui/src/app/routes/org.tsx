/**
 * Decision record (GUI rework F, 2026-12-08; owner slice P3):
 * - Contacts is reachable when at least one directory can supply it. Both entries use ContactsScreen.
 * - `available.org` is the organisation page's one rule and lives here (critic-486 m7, 2026-12-09): the shell
 *   adds none of its own, so a later slice can loosen or tighten it in this file alone. It reads the
 *   organisation domain that the shell still provides (P3-F3): an availability function may use hooks and runs
 *   inside that provider, so `useOrgDomain()` there is the shell's own domain. The page is shown while the
 *   domain's snapshot is anything but `unwired`; the provider is the single source, so the shell's own probe of
 *   the snapshot (signed in, the live source read an empty organisation list) is gone with the rule. A
 *   composition that brings its own provider is read the same way.
 * - P3 owns this file from here: org pill, org switcher, org dialog, account org line and the object org pill.
 *
 * Decision record (GUI rework P3 layer A, 2026-12-09; P3-plan §1.1, §1.2, §1.7, §2.1):
 * - The entry slots hand the shell to `features/org` screens; the feature owns the views and controllers, this
 *   file only names the slots. `accountOrgLine` is a hook the shell calls on every render, so it also carries
 *   the effect that clears a viewed organisation a refresh no longer lists.
 *
 * Decision record (GUI rework P3 layer B, 2026-12-09; P3-plan §1.3, §2.1, coordinator ruling on #499):
 * - `pages.org` is the new overview. Features do not import `app/`, so this file reads which pages are available
 *   (chat for 发消息, org-manage for 编辑组织) and hands them to the screen.
 * - `createPorts` adds the shared avatar loader, `avatar: createAvatarPorts(input)`; the organisation pages only
 *   read avatars through it.
 *
 * Decision record (GUI rework P3 layer C, 2026-12-09; P3-plan §1.4):
 * - `pages['org-manage']` is the manage page; it reads the route's `orgId` and tab and the same avatar ports.
 *
 * Decision record (#2671, 2026-12-24):
 * - `OrgOverviewRoute` composes `LoginExpiredNotice` into `OrgOverviewScreen` so an expired sign-in re-reads
 *   account status on open and offers one-click relogin before navigating to 用户设置 to follow progress.
 */
import {
  AgentOrgPanel,
  ObjectOrgPillScreen,
  OrgDialogScreen,
  OrgManageScreen,
  OrgOverviewScreen,
  OrgPillScreen,
  OrgSwitcherScreen,
  useAccountOrgLine,
  useCurrentInviteOrg,
  useOrgDomain,
} from '../../features/org';
import { createAvatarPorts, type AvatarPorts } from '../../features/avatar';
import { pendingNotificationTarget, presentPendingNotification, type MemberPresentationProof } from '../../features/notifications';
import {
  ContactAgentOwner,
  ContactsScreen,
  LoginExpiredNotice,
  createContactUsersPort,
  useAccountSettings,
  type ContactUsersPort,
} from '../../features/account';
import { userAddress } from '../../lib/user-address';
import type { GuiRoute } from '../../state/routes';
import { usePageAvailable } from '../page-availability';
import { defineRouteModule, type RouteContext } from './types';

interface OrgPorts {
  readonly avatar: AvatarPorts;
  readonly users?: ContactUsersPort;
}

function ContactsRoute({ ctx }: { readonly ctx: RouteContext<OrgPorts> }) {
  const chat = usePageAvailable('chat');
  const agentCreate = usePageAvailable('agent-create');
  const agentEdit = usePageAvailable('agent-edit');
  const session = useAccountSettings(ctx.capabilities.account);
  const { account, device } = session.snapshot;
  const owner = session.statusLoaded && !session.busy && session.logoutState?.status !== 'unknown'
    && session.logoutState?.nextAction !== 'inspect' && account.status === 'authenticated'
    && !account.loginExpired && device.status === 'ready' ? account.owner?.trim().replace(/^user:/, '') || null : null;
  const { chatSend, chatSession } = ctx.capabilities;
  const canMessage = chat && !!owner && !!chatSend && userAddress(chatSession?.actor) === `user:${owner}`;
  return (
    <ContactsScreen
      shell={ctx.shell}
      access={{ chat: canMessage, owner, agentCreate, agentEdit }}
      agents={ctx.capabilities.agents}
      chatTargets={ctx.capabilities.chatTargets}
      users={ctx.ports?.users}
      avatarPorts={ctx.ports?.avatar}
      renderRemoteAgentDetails={owner && ctx.capabilities.orgSource?.agentListing ? (agent) => (
        agent.owner === owner ? (
          <AgentOrgPanel key={agent.id} agentId={agent.id} agentName={agent.name}
            dispatch={ctx.dispatch} onListingSaved={ctx.shell.toast} listingOnly />
        ) : null
      ) : undefined}
    />
  );
}

function OrgManageRoute({ ctx, route }: {
  readonly ctx: RouteContext<OrgPorts>;
  readonly route: Extract<GuiRoute, { page: 'org-manage' }>;
}) {
  const { account } = useAccountSettings(ctx.capabilities.account).snapshot;
  const createAgent = usePageAvailable('agent-create');
  const owner = account.status === 'authenticated' ? account.owner?.replace(/^user:/, '') : undefined;
  return <OrgManageScreen shell={ctx.shell} route={{ orgId: route.orgId, tab: route.tab }} avatarPorts={ctx.ports?.avatar}
    agentAccess={owner ? { owner, createAgent } : undefined} />;
}

function OrgOverviewRoute({ ctx, route }: {
  readonly ctx: RouteContext<OrgPorts>;
  readonly route: Extract<GuiRoute, { page: 'org' }>;
}) {
  const chat = usePageAvailable('chat');
  const manage = usePageAvailable('org-manage');
  const inviteOrg = useCurrentInviteOrg(ctx.shell.currentOrgId);
  const toolbarInviteOrgId = ctx.authenticated && !ctx.shell.compact ? inviteOrg?.id : undefined;
  const notificationRoute = JSON.stringify({ page: 'org', orgId: route.orgId, tab: 'members' });
  const pendingTarget = pendingNotificationTarget(
    ctx.state.sessionIdentity,
    ctx.state.navigationInstance ?? 0,
    notificationRoute,
    ctx.capabilities.chatSession?.generation,
  );
  return (
    <OrgOverviewScreen
      shell={ctx.shell}
      route={{ orgId: route.orgId, tab: route.tab }}
      access={{ chat, manage, toolbarInviteOrgId }}
      avatarPorts={ctx.ports?.avatar}
      navigationInstance={ctx.state.navigationInstance}
      notice={(
        <LoginExpiredNotice
          accountActions={ctx.capabilities.account}
          onOpenSettings={() => ctx.shell.navigate({ page: 'settings' })}
        />
      )}
      onMembersPresented={(proof: MemberPresentationProof, isLive?: () => boolean) => presentPendingNotification(
        ctx.state.sessionIdentity,
        ctx.state.navigationInstance ?? 0,
        notificationRoute,
        proof,
        ctx.capabilities.chatSession?.generation,
        isLive,
      )}
      expectedOrgId={pendingTarget?.orgId}
      expectedSpaceId={pendingTarget?.spaceId}
      expectedAccount={ctx.state.sessionIdentity ?? ctx.capabilities.chatSession?.actor ?? null}
      notificationTarget={pendingTarget !== null}
    />
  );
}

function useOrgAvailable(): boolean {
  return useOrgDomain().snapshot.status !== 'unwired';
}

function OrgSwitcherRoute({ ctx }: { readonly ctx: RouteContext<OrgPorts> }) {
  const manage = usePageAvailable('org-manage');
  const roster = usePageAvailable('org');
  const { account, device } = useAccountSettings(ctx.capabilities.account).snapshot;
  const owner = account.status === 'authenticated' && !account.loginExpired && device.status === 'ready'
    ? account.owner?.trim() : undefined;
  return <OrgSwitcherScreen shell={ctx.shell} manage={manage} roster={roster} owner={owner} />;
}

function OrgDialogRoute({ ctx, initialMode }: { readonly ctx: RouteContext<OrgPorts>; readonly initialMode: 'create' | 'join' | 'request' }) {
  const { account, device } = useAccountSettings(ctx.capabilities.account).snapshot;
  const session = account.status === 'authenticated' && !account.loginExpired ? account : null;
  const accountOwner = session?.owner?.trim() || null;
  const accountName = accountOwner && (session?.username?.trim() || accountOwner);
  return <OrgDialogScreen shell={ctx.shell} accountName={accountName} accountOwner={accountOwner}
    deviceReady={device.status === 'ready'} initialMode={initialMode} />;
}

export const orgModule = defineRouteModule<OrgPorts>({
  id: 'org',
  createPorts: (input) => ({
    avatar: createAvatarPorts(input),
    users: createContactUsersPort(input.client, input.methodAccess),
  }),
  pages: {
    contacts: (ctx) => <ContactsRoute ctx={ctx} />,
    org: (ctx) => <OrgOverviewRoute ctx={ctx} route={ctx.route} />,
    'org-manage': (ctx) => <OrgManageRoute ctx={ctx} route={ctx.route} />,
  },
  available: {
    contacts: ({ capabilities, ports }) => capabilities.agents?.list !== undefined || ports?.users !== undefined,
    org: useOrgAvailable,
    'org-manage': useOrgAvailable,
  },
  popovers: {
    'org-switcher': ctx => <OrgSwitcherRoute ctx={ctx} />,
    'org-dialog': (ctx) => <OrgDialogRoute ctx={ctx} initialMode="create" />,
    'org-join-dialog': (ctx) => <OrgDialogRoute ctx={ctx} initialMode="join" />,
    'org-request-dialog': (ctx) => <OrgDialogRoute ctx={ctx} initialMode="request" />,
  },
  objectOrgPill: ({ shell, subject, capabilities }) => (
    <>
      {subject.kind === 'agent' && <ContactAgentOwner agents={capabilities.agents} agentId={subject.agentId} />}
      <ObjectOrgPillScreen shell={shell} subject={subject} />
    </>
  ),
  sidebar: {
    orgPill: ({ shell }) => <OrgPillScreen shell={shell} />,
    accountOrgLine: ({ shell }) => useAccountOrgLine(shell),
  },
});
