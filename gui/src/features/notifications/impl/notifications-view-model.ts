/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.1, §1.2, §2 view-model types):
 * - `text` is the daemon's final sentence and is shown as is; the GUI never builds copy from `kind`, so a new kind
 *   still shows its text. A target the GUI does not know makes the row not clickable.
 * - Targets map to routes: a device to `{ page:'device', deviceId, section? }`, an organisation to
 *   `{ page:'org', orgId: target.org, tab:'members' }` (the contract's `org` is the organisation id P3 uses).
 * - Times: today as `HH:MM`, yesterday as 「昨天 HH:MM」, earlier as 「M月D日」, local time.
 */
import type { DeviceSection, GuiRoute, OrgTab } from '../../../state/routes';
import type { NoticeItem } from './notifications-api';

export type NotificationsStatus = 'loading' | 'ready' | 'empty' | 'error' | 'unavailable';

export interface NotificationItemViewModel {
  readonly id: string;
  readonly text: string;
  readonly timeLabel: string;
  readonly unseen: boolean;
  readonly openable: boolean;
}

export interface NotificationsViewModel {
  readonly status: NotificationsStatus;
  readonly items: readonly NotificationItemViewModel[];
  readonly hasMore: boolean;
  readonly loadingMore: boolean;
  readonly markingAll?: boolean;
  readonly unseenOnly?: boolean;
  readonly unseenCount?: number;
}

export interface NotificationsActions {
  readonly onOpenItem?: (id: string) => void;
  readonly onShowAll?: () => void;
  readonly onReadAll?: () => void;
  readonly onFilter?: (unseenOnly: boolean) => void;
  readonly onLoadMore?: () => void;
  readonly onRetry?: () => void;
}

export const NOTIFICATIONS_COPY = {
  title: '通知',
  all: '全部',
  recent: '最近',
  readAll: '全部已读',
  unseen: '未读',
  noUnseen: '暂无未读通知',
  openFailed: '暂时无法打开成员名册，请检查网络和组织访问权限。',
  markFailed: '未能确认已读状态，请重新查看通知。',
  empty: '暂无通知',
  failed: '通知加载失败',
  retry: '重试',
  loadMore: '加载更多',
} as const;

const DEVICE_SECTIONS: readonly DeviceSection[] = ['overview', 'provider-keys', 'platforms', 'diagnostics', 'updates'];
const ORG_TABS: readonly OrgTab[] = ['overview', 'members', 'sub-orgs', 'machines', 'topology', 'files', 'invites'];

function pad(value: number): string {
  return String(value).padStart(2, '0');
}

function startOfDay(ms: number): number {
  const date = new Date(ms);
  date.setHours(0, 0, 0, 0);
  return date.getTime();
}

export function noticeTimeLabel(atMs: number, nowMs: number): string {
  const date = new Date(atMs);
  const clock = `${pad(date.getHours())}:${pad(date.getMinutes())}`;
  const dayDiff = Math.round((startOfDay(nowMs) - startOfDay(atMs)) / 86_400_000);
  if (dayDiff <= 0) return clock;
  if (dayDiff === 1) return `昨天 ${clock}`;
  return `${date.getMonth() + 1}月${date.getDate()}日`;
}

/** The route a notification opens, or null when its target is not one the GUI knows. */
export function noticeRoute(target: unknown): GuiRoute | null {
  if (!target || typeof target !== 'object') return null;
  const value = target as Record<string, unknown>;
  if (value.kind === 'device' && typeof value.deviceId === 'string' && value.deviceId) {
    if (value.section === undefined) return { page: 'device', deviceId: value.deviceId };
    if (DEVICE_SECTIONS.includes(value.section as DeviceSection)) {
      return { page: 'device', deviceId: value.deviceId, section: value.section as DeviceSection };
    }
    return null;
  }
  if (value.kind === 'org' && typeof value.org === 'string' && value.org && ORG_TABS.includes(value.tab as OrgTab)) {
    return { page: 'org', orgId: value.org, tab: value.tab as OrgTab };
  }
  return null;
}

export function toNotificationItem(item: NoticeItem, nowMs: number): NotificationItemViewModel {
  return {
    id: item.id,
    text: item.text,
    timeLabel: noticeTimeLabel(item.atMs, nowMs),
    unseen: item.unseen,
    openable: noticeRoute(item.target) !== null,
  };
}
