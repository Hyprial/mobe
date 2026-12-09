/**
 * Decision record (GUI rework F, 2026-12-08; owner slice P5):
 * - Pages feed and notifications are placeholders (page name only) until P5 builds them.
 * - A placeholder offers no entry (coordinator ruling, critic-486 m8, 2026-12-09): `feed` is
 *   `available: () => false` until P5 builds it, so the sidebar draws no 动态 button and a route to the feed
 *   lands on the first shown page. P5 removes the line with the placeholder.
 * - No bell until P5 supplies it (F-interfaces.md §7.2). The previous GUI kept a local history of this app's own
 *   warnings and errors behind the bell; the prototype has no such list and shows daemon notifications there, so
 *   the history is deleted and its outcome reaches the user as a toast only. The module therefore supplies neither
 *   the `notifications` popover nor an unread count, and the shell draws no bell while both are missing.
 * - P5 owns this file from here: the feed, the notifications and their ports.
 */
import { PlaceholderPage } from '../../components/shell';
import { defineRouteModule } from './types';

export const feedModule = defineRouteModule<undefined>({
  id: 'feed',
  pages: {
    feed: () => <PlaceholderPage title="动态" />,
    notifications: () => <PlaceholderPage title="通知" />,
  },
  available: {
    feed: () => false,
  },
});
