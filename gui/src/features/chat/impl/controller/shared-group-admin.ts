/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.7, §1.12–§1.15):
 * - The panel and mention picker observe the same server member list. Mutations are serialized by the existing
 *   group admin controller, including an unsettled operation that must retain its key when the panel closes.
 */
import { useSyncExternalStore } from 'react';
import { EMPTY_GROUP_ADMIN_SNAPSHOT, GroupAdminController, type GroupAdminApi, type GroupAdminPort } from '../../../chat-channels';

type Report = NonNullable<GroupAdminPort['reportUnavailable']>;
const noSubscription = () => () => {};
const emptySnapshot = () => EMPTY_GROUP_ADMIN_SNAPSHOT;

const sessions = new WeakMap<GroupAdminApi, { controller: GroupAdminController; report: { current: Report } }>();

export function useSharedGroupAdmin(api: GroupAdminApi | undefined, reporter: Report) {
  let entry = api ? sessions.get(api) : undefined;
  if (api && !entry) {
    const report = { current: reporter };
    const controller = new GroupAdminController({ api, reportUnavailable: (subject, detail) => report.current(subject, detail) });
    sessions.set(api, (entry = { controller, report }));
  }
  if (entry) entry.report.current = reporter;
  const controller = entry?.controller ?? null;
  const snapshot = useSyncExternalStore(controller?.subscribe ?? noSubscription, controller?.getSnapshot ?? emptySnapshot);
  return { controller, snapshot };
}
