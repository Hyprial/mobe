/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.10, §2, F-interfaces §8.3, §9.6, §9.10):
 * - This module owns the feed and notifications pages, the `notifications` popover and the two sidebar values.
 *   Its ports are the feed and notifications adapters and the shared avatar loader, built once per connection from
 *   the same client the capabilities use, so the Contract Mock preview and the formal entry share one path.
 * - A page is offered only while its ports exist and its list method is served; otherwise there is no entry and a
 *   route to it lands on the first shown page. The bell follows the notifications page (F §9.10): no served list,
 *   no bell. The sidebar values read nothing while their list is not served.
 * - A continuation goes through the composed `capabilities.groupPost`; the feed never imports chat-channels.
 * - The viewed organisation is read in `viewedOrg` alone. Until P3's `resolveViewedOrgId` reaches intg it is
 *   `shell.currentOrgId`; null means no organisation is named to the daemon.
 * - The read dwell stops while any shell popover or modal is open (`state.shell.popover`).
 */
import { useNotifyUnavailable } from '../../components/notifications';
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
import type { GuiRoute } from '../../state/routes';
import { defineRouteModule, type RouteContext } from './types';

export interface FeedPorts {
  readonly feed: FeedApi;
  readonly notifications: NotificationsPort;
  readonly avatar: AvatarPorts;
}

type FeedContext = RouteContext<FeedPorts>;
type FeedPageRoute = Extract<GuiRoute, { page: 'feed' }>;

/** The organisation the feed asks the daemon about. */
export function viewedOrg(ctx: FeedContext): string | null {
  return ctx.shell.currentOrgId;
}

function servedFeed(ctx: Pick<FeedContext, 'ports' | 'canCall'>): FeedApi | undefined {
  return ctx.canCall('feed.list') ? ctx.ports?.feed : undefined;
}

function servedNotifications(ctx: Pick<FeedContext, 'ports' | 'canCall'>): NotificationsPort | undefined {
  return ctx.canCall('notifications.list') ? ctx.ports?.notifications : undefined;
}

function FeedPage({ ctx, route }: { readonly ctx: FeedContext; readonly route: FeedPageRoute }) {
  const notifyUnavailable = useNotifyUnavailable();
  const { model, actions } = useFeedController({
    feed: servedFeed(ctx),
    avatar: ctx.ports?.avatar,
    reply: ctx.capabilities.groupPost,
    route,
    viewedOrg: viewedOrg(ctx),
    popoverOpen: (ctx.state.shell?.popover ?? null) !== null,
    navigate: ctx.shell.navigate,
    toast: ctx.shell.toast,
    notifyUnavailable,
  });
  return <FeedView model={model} actions={actions} />;
}

function Notifications({ ctx, mode }: { readonly ctx: FeedContext; readonly mode: 'popover' | 'page' }) {
  const notifyUnavailable = useNotifyUnavailable();
  const { model, actions } = useNotificationsController({
    port: servedNotifications(ctx),
    mode,
    navigate: ctx.shell.navigate,
    closePopover: ctx.shell.closePopover,
    notifyUnavailable,
    toast: ctx.shell.toast,
  });
  return mode === 'popover'
    ? <NotificationsPopoverView model={model} actions={actions} />
    : <NotificationsPageView model={model} actions={actions} />;
}

export const feedModule = defineRouteModule<FeedPorts>({
  id: 'feed',
  createPorts: (input) => ({
    feed: createFeedApiFromClient(input.client, { access: input.methodAccess }),
    notifications: createNotificationsPortFromClient(input.client, { access: input.methodAccess }),
    avatar: createAvatarPorts(input),
  }),
  pages: {
    feed: (ctx) => <FeedPage ctx={ctx} route={ctx.route} />,
    notifications: (ctx) => <Notifications ctx={ctx} mode="page" />,
  },
  available: {
    feed: (ctx) => servedFeed(ctx) !== undefined,
    notifications: (ctx) => servedNotifications(ctx) !== undefined,
  },
  popovers: {
    notifications: (ctx) => <Notifications ctx={ctx} mode="popover" />,
  },
  sidebar: {
    notificationsUnread: (ctx) => useNotificationsBadge(servedNotifications(ctx)),
    feedUnread: (ctx) => useFeedEntryBadge(servedFeed(ctx), viewedOrg(ctx)),
  },
});
