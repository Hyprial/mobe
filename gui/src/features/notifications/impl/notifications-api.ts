/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.1, §1.2, §3 通知, C §2.4, owner decisions #34–#36):
 * - The only place that names `notifications.*`. Notifications belong to the person, so no call carries `org`.
 * - Every call asks `accessRefusal` first; a refused method answers `method-refused` without dispatch, which is
 *   also what a real daemon gives before W4 implements the methods (`METHOD_NOT_FOUND`).
 * - `notifications.seen` accepts exactly one target, either `eventId` or `throughSeq`; after an unknown
 *   result the store reads `notifications.status` again instead of resending.
 * - There is no settings method: desktop notifications and the daily mail digest were removed (#36).
 */
import { ClientError, accessRefusal, methodRefusal, type MethodAccess } from '../../../client';
import type { DispatchState } from '../../../client/types';
import type {
  NotificationsListParams,
  NotificationsListResult,
  NotificationsSeenResult,
  NotificationsStatusResult,
} from '../../../client/generated/types';
import type { GeneratedClient } from '../../../client/generated';

export type NoticeItem = NotificationsListResult['items'][number];

export type NotificationsOutcome<T> =
  | { readonly status: 'ok'; readonly value: T }
  | { readonly status: 'method-refused'; readonly code: string; readonly source: string }
  | { readonly status: 'error'; readonly code: string | null; readonly dispatch?: DispatchState };

export interface NotificationsPort {
  readonly list: (params: NotificationsListParams) => Promise<NotificationsOutcome<NotificationsListResult>>;
  readonly seen: (params: { readonly throughSeq?: number; readonly eventId?: string }) => Promise<NotificationsOutcome<NotificationsSeenResult>>;
  readonly status: () => Promise<NotificationsOutcome<NotificationsStatusResult>>;
}

export interface NotificationsPortOptions {
  readonly access?: MethodAccess;
}

type NotificationsClient = Partial<Pick<GeneratedClient, 'notifications'>>;

export function createNotificationsPortFromClient(
  client: NotificationsClient,
  options: NotificationsPortOptions = {},
): NotificationsPort {
  async function call<T>(
    method: string,
    params: unknown,
    run: (api: GeneratedClient['notifications']) => Promise<T>,
  ): Promise<NotificationsOutcome<T>> {
    const refusal = accessRefusal(options.access, method, params);
    if (refusal !== null) return { status: 'method-refused', code: refusal.code, source: method };
    if (!client.notifications) return { status: 'method-refused', code: 'GUI_CAPABILITY_UNAVAILABLE', source: method };
    try {
      return { status: 'ok', value: await run(client.notifications) };
    } catch (error) {
      const refused = methodRefusal(error);
      if (refused !== null) return { status: 'method-refused', code: refused.code, source: refused.source ?? method };
      return {
        status: 'error',
        code: error instanceof ClientError ? error.code : null,
        ...(error instanceof ClientError ? { dispatch: error.dispatch } : {}),
      };
    }
  }

  return {
    list: (params) => call('notifications.list', params, (api) => api.list(params)),
    seen: (params) => call('notifications.seen', params, (api) => api.seen(params)),
    status: () => call('notifications.status', {}, (api) => api.status({})),
  };
}
