/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.2, owner decision #36):
 * - Full notifications page wrapped in `ShellPage title="通知"` (default shell back control, no `onBack`).
 * - Contains a single 「最近」 section backed by `NotificationsList`; the prototype's delivery-preferences block
 *   (「通知方式」) is intentionally omitted.
 */
import { useId } from 'react';
import { Button } from '../../../components/primitives';
import { ShellPage } from '../../../components/shell';
import { NotificationsList, ReadAll, type NotificationsViewProps } from './NotificationsPopoverView';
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
          {actions.onFilter ? (
            <div className="notifications-controls">
              <Button variant={model.unseenOnly ? 'ghost' : 'secondary'} size="sm" aria-pressed={!model.unseenOnly}
                onClick={() => actions.onFilter?.(false)}>
                {NOTIFICATIONS_COPY.all}
              </Button>
              <Button variant={model.unseenOnly ? 'secondary' : 'ghost'} size="sm" aria-pressed={!!model.unseenOnly}
                onClick={() => actions.onFilter?.(true)}>
                <span>{NOTIFICATIONS_COPY.unseen}</span>
                {model.unseenCount ? <span>{model.unseenCount}</span> : null}
              </Button>
              <ReadAll model={model} actions={actions} />
            </div>
          ) : null}
          <NotificationsList model={model} actions={actions} />
        </section>
      </div>
    </ShellPage>
  );
}
