/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.1, §1.2, §2):
 * - #3224 and #3226. Only a mounted destination reached with a fresh roster can acknowledge a member event.
 * - A row opens its target's route and closes the popover; 「全部」 opens the page and closes the popover. A row whose
 *   target the GUI does not know has no action.
 * - A refused list is reported once through the unavailable notice; the view then shows the unavailable state.
 * - A failed 加载更多 says 「通知加载失败」 through the shared toast; a refused one goes through the unavailable notice.
 */
import { useEffect, useLayoutEffect, useMemo, useRef } from 'react';
import type { GuiRoute } from '../../../state/routes';
import type { NotificationsPort } from './notifications-api';
import { notificationsStoreFor, useNotificationsState } from './notifications-store';
import {
  NOTIFICATIONS_COPY,
  noticeRoute,
  toNotificationItem,
  type NotificationsActions,
  type NotificationsViewModel,
} from './notifications-view-model';

type MemberRoute = Extract<GuiRoute, { page: 'org' }>;
type Session = string | null | undefined;
const visits = new WeakMap<object, { orgId: string; session: Session; acknowledge: () => void }>();

export function confirmNotificationVisit(route: MemberRoute, session: Session, membersVisible: boolean) {
  const token = route.notificationVisit;
  if (!token) return;
  const visit = visits.get(token);
  visits.delete(token);
  if (membersVisible && visit && visit.session === session && route.orgId === visit.orgId && route.tab === 'members') {
    visit.acknowledge();
  }
}

export interface NotificationsControllerInput {
  readonly session?: Session;
  readonly readMembers?: (orgId: string) => Promise<boolean>;
  readonly port: NotificationsPort | undefined;
  readonly mode: 'popover' | 'page';
  readonly navigate: (route: GuiRoute) => void;
  readonly closePopover: () => void;
  readonly notifyUnavailable: (subject: string, detail: { readonly source?: string; readonly code?: string }) => void;
  readonly toast: (message: string) => void;
  readonly now?: () => number;
}

export function useNotificationsController(input: NotificationsControllerInput): {
  readonly model: NotificationsViewModel;
  readonly actions: NotificationsActions;
} {
  const { port, mode, navigate, closePopover, notifyUnavailable, toast } = input;
  const state = useNotificationsState(port);
  const now = input.now ?? Date.now;
  const mounted = useRef(true);
  const visitGeneration = useRef(0);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; visitGeneration.current += 1; };
  }, [port, mode, input.session]);

  useEffect(() => {
    if (port) void notificationsStoreFor(port).load();
  }, [port, mode, input.session]);

  const reported = useRef<string | null>(null);
  useEffect(() => {
    const refusal = state.refusal;
    if (refusal === null) {
      reported.current = null;
      return;
    }
    const key = `${refusal.source} · ${refusal.code}`;
    if (reported.current === key) return;
    reported.current = key;
    notifyUnavailable('通知', refusal);
  }, [notifyUnavailable, state.refusal]);

  const routes = useMemo(
    () => new Map(state.items.map((item) => [item.id, noticeRoute(item.target)] as const)),
    [state.items],
  );

  const nowMs = now();
  const model: NotificationsViewModel = {
    status: port ? state.status : 'unavailable',
    items: state.items.map((item) => toNotificationItem(item, nowMs)),
    hasMore: state.nextCursor !== null,
    loadingMore: state.loadingMore,
    markingAll: state.markingAll,
    unseenOnly: state.unseenOnly,
    unseenCount: state.unseenCount,
  };

  if (!port) return { model, actions: {} };
  const store = notificationsStoreFor(port);
  const actions: NotificationsActions = {
    onOpenItem: async (id) => {
      const route = routes.get(id);
      if (!route || state.status !== 'ready') return;
      const visit = ++visitGeneration.current;
      if (route.page === 'org' && route.orgId && route.tab === 'members') {
        const ok = await input.readMembers?.(route.orgId).catch(() => false);
        if (visit !== visitGeneration.current || !mounted.current) return;
        if (!ok) {
          toast(NOTIFICATIONS_COPY.openFailed);
          return;
        }
        const notificationVisit = {};
        if (state.items.some(item => item.id === id && item.unseen)) {
          visits.set(notificationVisit, {
            orgId: route.orgId,
            session: input.session,
            acknowledge: () => { void store.markSeen(id); },
          });
        }
        navigate({ ...route, notificationVisit });
      } else {
        navigate(route);
      }
      if (mode === 'popover') closePopover();
    },
    onShowAll: mode === 'popover'
      ? () => {
        navigate({ page: 'notifications' });
        closePopover();
      }
      : undefined,
    onLoadMore: () => {
      void store.loadMore().then((outcome) => {
        if (!mounted.current || outcome === null) return;
        if (outcome.status === 'method-refused') notifyUnavailable('通知', { source: outcome.source, code: outcome.code });
        else if (outcome.status === 'error') toast(NOTIFICATIONS_COPY.failed);
      });
    },
    onFilter: mode === 'page' ? (value) => {
      visitGeneration.current += 1;
      void store.load(value);
    } : undefined,
    onReadAll: state.status === 'ready' && (state.unseenCount > 0 || state.items.some(item => item.unseen))
      ? () => {
        if (state.markingAll) return;
        void store.markSeen().then(ok => {
          if (!ok && mounted.current) toast(NOTIFICATIONS_COPY.markFailed);
        });
      }
      : undefined,
    onRetry: () => { void store.load(state.unseenOnly); },
  };
  return { model, actions };
}
