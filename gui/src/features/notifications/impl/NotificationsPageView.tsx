/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.2, owner decision #36):
 * - Full notifications page wrapped in `ShellPage title="通知"` (default shell back control, no `onBack`).
 * - Contains a single 「最近」 section backed by `NotificationsList`; the prototype's delivery-preferences block
 *   (「通知方式」) is intentionally omitted.
 */
import { useId } from 'react';
import { ShellPage } from '../../../components/shell';
import { NotificationsList, type NotificationsViewProps } from './NotificationsPopoverView';
import { NOTIFICATIONS_COPY } from './notifications-view-model';
import './notifications.css';

/** Full notifications page displaying the recent notifications section. */
export function NotificationsPageView({ model, actions }: NotificationsViewProps) {
  const headingId = useId();

  return (
    <ShellPage title={NOTIFICATIONS_COPY.title}>
      <div className="notifications-page" data-page="notifications">
        <section className="notifications-section" aria-labelledby={headingId}>
          <h2 id={headingId} className="notifications-section__title">
            {NOTIFICATIONS_COPY.recent}
          </h2>
          <NotificationsList model={model} actions={actions} />
        </section>
      </div>
    </ShellPage>
  );
}
