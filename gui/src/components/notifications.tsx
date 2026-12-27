/*
 * Decision record (unavailable copy to notifications, PR 1f/F0, 2026-11-14):
 * - Owner rule: a function that is unavailable is not explained on the page.
 *   Without a capability port the control is not rendered; with a port whose
 *   call is refused the control stays operable and the refusal is reported
 *   when the user operates it, through the regular toast (state/appReducer push-notice).
 * - The provider is mounted by the shared AppShell, so preview and formal
 *   entries behave identically. This module reads no build mode and no dev
 *   token and imports state/types only.
 * - The unavailable text is `${subject}暂不可用。` with warning tone; the
 *   toast leaves after the usual delay (autoDismiss), so it never becomes a
 *   permanent toast over the corner of the screen. A technical reason or code is
 *   never put into the toast text; it travels as the notice `source`
 *   (`source · code`), which no surface reads (see the next decision record).
 * - Without a provider the notify function throws: a missing provider must
 *   fail a test instead of swallowing the message.
 * Decision record (GUI rework F, 2026-12-09): the local notification centre is deleted. Until
 * this change a refused call also left an entry in a notification history behind the bell, and
 * only that entry showed the `source · code`. The prototype has no such history: its bell shows
 * daemon notifications, which the notifications slice reads from the daemon and not from this
 * queue (F-interfaces §7.2, §8.8-5 and §9.6). No surface reads `source`: a refusal reaches the
 * user as the toast text alone, and the only reader is the queue's own de-duplication in the
 * reducer. The reason and the code stay in `source` as data, so a later surface could show them
 * without touching the callers.
 * Decision record (#2881, 2026-12-25): `useRootLength` publishes one measured length of an element as a custom property
 * on the document root, so that the notice dock and the chat composer, which live in different subtrees, can leave room
 * for each other in CSS. The dock publishes `--ui-notice-height`, the chat page `--ui-composer-height`.
 */
import { createContext, useCallback, useContext, useLayoutEffect, useRef, type Dispatch, type ReactNode, type RefObject } from 'react';
import type { AppAction, NoticeAction, NoticeTone } from '../state/types';

export interface NotifyInput {
  readonly tone: NoticeTone;
  readonly text: string;
  readonly source?: string;
  readonly autoDismiss?: boolean;
  readonly action?: NoticeAction;
  readonly identity?: string;
}

export type Notify = (input: NotifyInput) => void;

export interface UnavailableDetail {
  readonly code?: string;
  readonly reason?: string;
  readonly source?: string;
}

const MISSING_PROVIDER = 'notifications provider is missing';

const NotifyContext = createContext<Notify | null>(null);

export function NotificationsProvider({
  dispatch,
  children,
}: {
  readonly dispatch: Dispatch<AppAction>;
  readonly children: ReactNode;
}) {
  const notify = useCallback<Notify>(
    (input) => dispatch({ type: 'push-notice', ...input }),
    [dispatch],
  );
  return <NotifyContext.Provider value={notify}>{children}</NotifyContext.Provider>;
}

export function useNotify(): Notify {
  const notify = useContext(NotifyContext);
  return (
    notify ??
    (() => {
      throw new Error(MISSING_PROVIDER);
    })
  );
}

export function useRootLength<E extends HTMLElement>(
  name: `--ui-${string}`,
  present: boolean,
  measure: (element: E) => number,
): RefObject<E | null> {
  const ref = useRef<E>(null);
  const latest = useRef(measure);
  latest.current = measure;
  useLayoutEffect(() => {
    const element = ref.current;
    if (!present || !element) return undefined;
    const root = document.documentElement;
    const publish = () => root.style.setProperty(name, `${Math.max(0, latest.current(element))}px`);
    publish();
    const sizes = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(publish);
    sizes?.observe(element);
    window.addEventListener('resize', publish);
    return () => {
      sizes?.disconnect();
      window.removeEventListener('resize', publish);
      root.style.removeProperty(name);
    };
  }, [name, present]);
  return ref;
}

export function unavailableText(subject: string): string {
  return `${subject}暂不可用。`;
}

export function unavailableNotice(subject: string, detail: UnavailableDetail = {}): NotifyInput {
  const { source, code } = detail;
  const origin = source && code ? `${source} · ${code}` : (source ?? code ?? subject);
  return { tone: 'warning', text: unavailableText(subject), source: origin, autoDismiss: true };
}

export function useNotifyUnavailable(): (subject: string, detail?: UnavailableDetail) => void {
  const notify = useNotify();
  return useCallback(
    (subject, detail) => notify(unavailableNotice(subject, detail)),
    [notify],
  );
}
