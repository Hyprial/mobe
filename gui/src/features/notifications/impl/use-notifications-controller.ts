/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.1, §1.2, §2):
 * - The popover and the page read the same per-port store. Opening the popover loads the first page. A row is marked
 *   seen only after its target presentation validates the one-shot navigation binding, after the popover may close;
 *   the page only loads.
 * - A row opens its target's route and closes the popover; 「全部」 opens the page and closes the popover. A row whose
 *   target the GUI does not know has no action.
 * - A refused list is reported once through the unavailable notice; the view then shows the unavailable state.
 * - The popover marks seen only after its own load succeeded and only while it is still open: closing it before the
 *   list answers, or a failed list, marks nothing.
 * - A failed 加载更多 says 「通知加载失败」 through the shared toast; a refused one goes through the unavailable notice.
 */
import { useEffect, useMemo, useRef } from 'react';
import type { GuiRoute } from '../../../state/routes';
import type { NotificationsPort } from './notifications-api';
import { notificationsStoreFor, registerPendingNotification, useNotificationsState } from './notifications-store';
import {
  NOTIFICATIONS_COPY,
  noticeRoute,
  toNotificationItem,
  type NotificationsActions,
  type NotificationsViewModel,
} from './notifications-view-model';

export interface NotificationsControllerInput {
  readonly port: NotificationsPort | undefined;
  readonly mode: 'popover' | 'page';
  readonly navigate: (route: GuiRoute) => void;
  readonly closePopover: () => void;
  readonly notifyUnavailable: (subject: string, detail: { readonly source?: string; readonly code?: string }) => void;
  readonly toast: (message: string) => void;
  readonly sessionIdentity?: string | null;
  readonly sessionGeneration?: string | null;
  readonly navigationInstance?: number;
  readonly resolveOrgTarget?: (orgId: string) => { readonly spaceId: string | null } | undefined;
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
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    if (!port) return undefined;
    const store = notificationsStoreFor(port);
    void store.load();
    return undefined;
  }, [port, mode]);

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
    hasUnseen: state.items.some((item) => item.unseen),
    unseenCount: state.unseenCount,
    markingAllSeen: state.markingAllSeen,
    unseenOnly: state.unseenOnly,
  };

  if (!port) return { model, actions: {} };
  const store = notificationsStoreFor(port);
  const actions: NotificationsActions = {
    onOpenItem: (id) => {
      const route = routes.get(id);
      if (!route) return;
      registerPendingNotification(
        input.sessionIdentity,
        (input.navigationInstance ?? 0) + 1,
        JSON.stringify(route),
        id,
        (eventId, isLive) => {
          const live = () => {
            const presentationToken = store.presentationToken(eventId);
            return (isLive?.() ?? true)
              && presentationToken !== null
              && store.isPresentationTokenCurrent(presentationToken, eventId);
          };
          store.markSeenWhenReady(eventId, live);
        },
        route.page === 'org' && route.orgId
          ? { orgId: route.orgId, spaceId: input.resolveOrgTarget?.(route.orgId)?.spaceId ?? null }
          : undefined,
        input.sessionGeneration,
      );
      navigate(route);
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
    onMarkAllSeen: () => { void store.markAllSeen(); },
    onToggleUnseen: () => { void store.load(!state.unseenOnly); },
    onRetry: () => { void store.load(); },
  };
  return { model, actions };
}
