/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §2):
 * - The notifications' public face for the route module `app/routes/feed.tsx`: the port, the bell badge and the
 *   popover and page views. Nothing here imports `features/feed`.
 */
export {
  createNotificationsPortFromClient,
  type NoticeItem,
  type NotificationsOutcome,
  type NotificationsPort,
} from './impl/notifications-api';
export { useNotificationsBadge } from './impl/notifications-store';
export { hasPendingNotification, pendingNotificationTarget, presentPendingNotification } from './impl/notifications-store';
export type { MemberPresentationProof } from './impl/notifications-store';
export {
  noticeRoute,
  type NotificationItemViewModel,
  type NotificationsActions,
  type NotificationsViewModel,
} from './impl/notifications-view-model';
export { NotificationsList, NotificationsPopoverView } from './impl/NotificationsPopoverView';
export { NotificationsPageView } from './impl/NotificationsPageView';
export {
  useNotificationsController,
  type NotificationsControllerInput,
} from './impl/use-notifications-controller';
