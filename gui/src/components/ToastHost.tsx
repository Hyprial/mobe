/*
 * Unified transient notification surface.
 *
 * Every action result flows through here as a stacked toast. Info/success auto-dismiss; warning/error stay until
 * dismissed unless the notice sets autoDismiss. The container is the polite live region (role=status); individual
 * toasts carry no role. The host sits above modal dialogs (--ui-z-toast) so a toast raised from a dialog is seen.
 *
 * Decision record (GUI rework F, 2026-12-09): toasts are the only local notification surface. The notification
 * centre that used to list an app's own warnings and errors is deleted, so nothing is mirrored into a history.
 * Decision record (GUI rework F, 2026-12-09): a notice may carry an action (`shell.toast(message, action)`), drawn
 * as one text button between the text and the close control. A toast that offers an action never leaves on its own,
 * whatever its tone or `autoDismiss`: a 「刷新」 that disappears before it can be used is an action dropped. The
 * action's `onSelect` is the caller's function, kept in the queue as it was handed over.
 * Decision record (#2881, 2026-12-25): a toast that stays until it is closed is docked in the page instead of floating
 * over it, where it hid the chat composer. One rule, `leavesOnItsOwn`, decides both the timer and the place. The dock
 * publishes how far it reaches up from the bottom of the window as `--ui-notice-dock`; dialogs, phone panels and the
 * floating toasts end above that line, so a toast raised from a dialog is seen without covering the dialog. The dialog's
 * backdrop still covers the whole window, or the page beside the dock would stay usable behind a modal.
 */
import { useCallback, useEffect, useLayoutEffect, useRef } from 'react';
import type { Dispatch } from 'react';
import type { AppAction, NoticeItem } from '../state/types';
import { MotionItem } from './motion';
import { Button } from './primitives';
import { Icon, type IconName } from './primitives/Icon';

const AUTO_DISMISS_MS = 4000;
const DOCK_VARIABLE = '--ui-notice-dock';

const TONE_ICONS: Readonly<Record<NoticeItem['tone'], IconName>> = {
  info: 'info',
  success: 'check-circle',
  warning: 'warning',
  error: 'warning-circle',
};

const TONE_LABELS: Readonly<Record<NoticeItem['tone'], string>> = {
  info: '提示',
  success: '成功',
  warning: '注意',
  error: '错误',
};

function leavesOnItsOwn(notice: NoticeItem): boolean {
  return !notice.action && (notice.autoDismiss ?? (notice.tone === 'info' || notice.tone === 'success'));
}

function useDockHeight(docked: boolean) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const dock = ref.current;
    if (!docked || !dock) return undefined;
    const root = document.documentElement;
    const publish = () => {
      root.style.setProperty(DOCK_VARIABLE, `${Math.max(0, window.innerHeight - dock.getBoundingClientRect().top)}px`);
    };
    publish();
    const sizes = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(publish);
    sizes?.observe(dock);
    window.addEventListener('resize', publish);
    return () => {
      sizes?.disconnect();
      window.removeEventListener('resize', publish);
      root.style.removeProperty(DOCK_VARIABLE);
    };
  }, [docked]);
  return ref;
}

function Toast({
  notice,
  dispatch,
}: {
  readonly notice: NoticeItem;
  readonly dispatch: Dispatch<AppAction>;
}) {
  const onDismiss = useCallback(() => dispatch({ type: 'dismiss-notice', id: notice.id }), [dispatch, notice.id]);
  const auto = leavesOnItsOwn(notice);

  useEffect(() => {
    if (!auto) {
      return undefined;
    }
    const timer = window.setTimeout(onDismiss, AUTO_DISMISS_MS);
    return () => window.clearTimeout(timer);
  }, [auto, onDismiss, notice.id]);

  return (
    <MotionItem preset="feedback" animate className={`toast toast-${notice.tone}`}>
      <span className="toast-tone" aria-hidden="true">
        <Icon name={TONE_ICONS[notice.tone]} size="sm" />
        {TONE_LABELS[notice.tone]}
      </span>
      <span className="toast-text">{notice.text}</span>
      {notice.action ? (
        <Button variant="text" size="sm" className="toast-action" onClick={notice.action.onSelect}>
          {notice.action.label}
        </Button>
      ) : null}
      <button
        type="button"
        className="toast-close"
        aria-label="关闭提示"
        onClick={onDismiss}
      >
        <Icon name="x" size="sm" />
      </button>
    </MotionItem>
  );
}

export function ToastHost({
  notices,
  dispatch,
}: {
  readonly notices: readonly NoticeItem[];
  readonly dispatch: Dispatch<AppAction>;
}) {
  const floating = notices.filter(leavesOnItsOwn);
  const staying = notices.filter((notice) => !leavesOnItsOwn(notice));
  const dock = useDockHeight(staying.length > 0);
  if (notices.length === 0) {
    return null;
  }
  return (
    <div className="toast-host" role="status" aria-live="polite" aria-atomic="false">
      {staying.length > 0 ? (
        <div className="toast-dock" ref={dock}>
          {staying.map((notice) => <Toast key={notice.id} notice={notice} dispatch={dispatch} />)}
        </div>
      ) : null}
      {floating.length > 0 ? (
        <div className="toast-float">
          {floating.map((notice) => <Toast key={notice.id} notice={notice} dispatch={dispatch} />)}
        </div>
      ) : null}
    </div>
  );
}
