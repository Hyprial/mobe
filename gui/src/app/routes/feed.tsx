/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.10, §2, F-interfaces §8.3, §9.6, §9.16):
 * - This module owns the feed and notifications pages, the `notifications` popover and the two sidebar values.
 *   Its ports are the feed and notifications adapters and the shared avatar loader, built once per connection from
 *   the same client the capabilities use, so the Contract Mock preview and the formal entry share one path.
 * - Authenticated readers can open connected views even when lists are refused. Badges stay silent.
 *   A declined read never produces a count, an empty list, or a seen acknowledgement.
 * - A continuation goes through the composed `capabilities.groupPost`; the feed never imports chat-channels.
 * - The route and badge follow the organisation switcher. A pending organisation list cannot trigger an unscoped read.
 * - The read dwell stops while any shell popover or modal is open (`state.shell.popover`).
 */
import { useCallback, useEffect } from 'react';
import { ErrorState, LoadingState } from '../../components/primitives';
import { ShellPage } from '../../components/shell';
import { useNotifyUnavailable } from '../../components/notifications';
import { useRestrictedGroups } from '../../features/chat';
import { resolveViewedOrgId, useOrgDomain, type OrgDomainSnapshot } from '../../features/org';
import { createAvatarPorts, type AvatarPorts } from '../../features/avatar';
import {
  createFeedApiFromClient,
  FeedView,
  useFeedController,
  useFeedEntryBadge,
  type FeedApi,
} from '../../features/feed';
import {
  createNotificationsPortFromClient,
  NotificationsPageView,
  NotificationsPopoverView,
  useNotificationsBadge,
  useNotificationsController,
  type NotificationsPort,
} from '../../features/notifications';
import { createMobilePairingApi, usePairingNotice, type MobilePairingApi } from '../../features/settings';
import type { GuiRoute } from '../../state/routes';
import { defineRouteModule, type RouteContext } from './types';

export interface FeedPorts {
  readonly feed: FeedApi;
  readonly notifications: NotificationsPort;
  readonly pairing?: MobilePairingApi;
  readonly avatar: AvatarPorts;
}

type FeedContext = RouteContext<FeedPorts>;
type FeedPageRoute = Extract<GuiRoute, { page: 'feed' }>;

/** The organisation the feed asks the daemon about. */
export function viewedOrg(ctx: FeedContext, snapshot?: OrgDomainSnapshot, requestedOrgId?: string): string | null | undefined {
  const resolved = snapshot ?? useOrgDomain().snapshot;
  if (requestedOrgId !== undefined) return typeof requestedOrgId === 'string' && requestedOrgId.trim() ? requestedOrgId : undefined;
  if (resolved.status === 'unwired') return ctx.shell.currentOrgId;
  if (resolved.orgs === null) return undefined;
  return resolveViewedOrgId(ctx.shell.currentOrgId, resolved);
}

function servedFeed(ctx: Pick<FeedContext, 'ports' | 'canCall'>): FeedApi | undefined {
  return ctx.canCall('feed.blocks.list') ? ctx.ports?.feed : undefined;
}

function servedNotifications(ctx: Pick<FeedContext, 'ports' | 'canCall'>): NotificationsPort | undefined {
  return ctx.canCall('notifications.list') ? ctx.ports?.notifications : undefined;
}

const pairingSeenAttempts = new WeakSet<NotificationsPort>();

function localPairing(ctx: FeedContext) {
  if (!ctx.authenticated || ctx.capabilities.hostLink || !ctx.ports?.pairing?.confirm) return undefined;
  return ctx.canCall('mobile.pair.status') && ctx.canCall('mobile.pair.create') ? ctx.ports.pairing : undefined;
}

function usePairingUnread(ctx: FeedContext) {
  const notice = usePairingNotice(localPairing(ctx), ctx.state.sessionIdentity, 'badge');
  return notice?.unseen ?? false;
}

function FeedGate({ ctx, route }: { readonly ctx: FeedContext; readonly route: FeedPageRoute }) {
  const { snapshot, gateway } = useOrgDomain();
  const org = viewedOrg(ctx, snapshot, route.orgId);
  if (org === undefined) {
    return (
      <ShellPage title="动态">
        {route.orgId !== undefined
          ? <ErrorState message="无法识别这条动态的来源组织。" />
          : snapshot.status === 'error'
            ? <ErrorState message="无法读取当前组织。" retryable onRetry={() => void gateway.refresh(null)} />
            : <LoadingState />}
      </ShellPage>
    );
  }
  return <FeedPage key={JSON.stringify([ctx.state.sessionIdentity, org])} ctx={ctx} route={route} org={org} />;
}

function FeedPage({ ctx, route, org }: { readonly ctx: FeedContext; readonly route: FeedPageRoute; readonly org: string | null }) {
  const notifyUnavailable = useNotifyUnavailable();
  const feed = servedFeed(ctx);
  const { navigate: open } = ctx.shell;
  const navigate = useCallback((next: GuiRoute) => {
    if (next.page === 'feed' && next.orgId === undefined && route.orgId !== undefined) {
      open({ ...next, orgId: route.orgId });
    } else open(next);
  }, [open, route.orgId]);
  const { model, actions } = useFeedController({
    feed,
    draftOwner: ctx.state.sessionIdentity,
    restrictedGroups: useRestrictedGroups(ctx.capabilities),
    avatar: ctx.ports?.avatar,
    reply: ctx.capabilities.groupPost,
    route,
    viewedOrg: org,
    popoverOpen: (ctx.state.shell?.popover ?? null) !== null,
    navigate,
    toast: ctx.shell.toast,
    notifyUnavailable,
  });
  const declined = () => notifyUnavailable('动态');
  return <FeedView model={model} actions={feed ? actions : {
    onSelectList: declined,
    onClearFilter: () => navigate({ page: 'feed' }),
    onRetry: declined,
  }} />;
}

function Notifications({ ctx, mode }: { readonly ctx: FeedContext; readonly mode: 'popover' | 'page' }) {
  const notifyUnavailable = useNotifyUnavailable();
  const port = servedNotifications(ctx);
  const orgSnapshot = useOrgDomain().snapshot;
  const pairing = localPairing(ctx);
  const notice = usePairingNotice(pairing, ctx.state.sessionIdentity, mode);
  const { model: ordinary, actions: connected } = useNotificationsController({
    port,
    mode,
    navigate: ctx.shell.navigate,
    closePopover: ctx.shell.closePopover,
    notifyUnavailable,
    toast: ctx.shell.toast,
    sessionIdentity: ctx.state.sessionIdentity,
    sessionGeneration: ctx.capabilities.chatSession?.generation,
    navigationInstance: ctx.state.navigationInstance,
    resolveOrgTarget: (orgId) => {
      const org = orgSnapshot.orgs?.find((row) => row.id === orgId);
      return org ? { spaceId: org.spaceId ?? null } : undefined;
    },
  });
  useEffect(() => {
    if (mode !== 'popover' || !port || !notice || ordinary.status !== 'ready' || !ordinary.hasUnseen
      || pairingSeenAttempts.has(port)) return;
    pairingSeenAttempts.add(port);
    connected.onMarkAllSeen?.();
  }, [connected, mode, notice, ordinary.hasUnseen, ordinary.status, port]);
  const original = port ? connected : {
    onRetry: () => notifyUnavailable('通知'),
    onShowAll: () => {
      ctx.shell.closePopover();
      ctx.shell.navigate({ page: 'notifications' });
    },
  };
  const retry = ordinary.status === 'error' || ordinary.status === 'unavailable';
  const model = notice ? {
    ...ordinary,
    status: 'ready' as const,
    items: [
      { ...notice, text: '手机请求连接这台电脑', timeLabel: '等待确认', openable: true },
      ...retry ? [{
        id: 'local-notifications-retry', unseen: false, openable: true, timeLabel: '',
        text: ordinary.status === 'error' ? '通知加载失败，重试' : '查看通知',
      }] : ordinary.items,
    ],
  } : ordinary;
  const actions = notice ? {
    ...original,
    onOpenItem: (id: string) => {
      if (retry && id === 'local-notifications-retry') return original.onRetry?.();
      if (notice.id !== id) return connected.onOpenItem?.(id);
      if (pairing?.notices?.get(ctx.state.sessionIdentity)?.id !== id) return;
      pairing.notices.seen(id);
      ctx.shell.openPopover('mobile-pairing');
    },
  } : original;
  return mode === 'popover'
    ? <NotificationsPopoverView model={model} actions={actions} />
    : <NotificationsPageView model={model} actions={actions} />;
}

export const feedModule = defineRouteModule<FeedPorts>({
  id: 'feed',
  createPorts: (input) => ({
    feed: createFeedApiFromClient(input.client, { access: input.methodAccess }),
    notifications: createNotificationsPortFromClient(input.client, { access: input.methodAccess }),
    pairing: createMobilePairingApi(input),
    avatar: createAvatarPorts(input),
  }),
  pages: {
    feed: (ctx) => <FeedGate ctx={ctx} route={ctx.route} />,
    notifications: (ctx) => <Notifications ctx={ctx} mode="page" />,
  },
  available: {
    feed: (ctx) => ctx.authenticated && !!ctx.ports?.feed,
    notifications: (ctx) => ctx.authenticated && !!ctx.ports?.notifications,
  },
  popovers: {
    notifications: (ctx) => <Notifications ctx={ctx} mode="popover" />,
  },
  sidebar: {
    notificationsUnread: (ctx) => useNotificationsBadge(servedNotifications(ctx)),
    pairingUnread: usePairingUnread,
    feedUnread: (ctx) => useFeedEntryBadge(servedFeed(ctx), viewedOrg(ctx)),
  },
});
