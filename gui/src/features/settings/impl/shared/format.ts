/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.4, §1.5, §1.8):
 * - Times read the way the prototype writes them: 今天 / 昨天 HH:MM within two days, otherwise M月D日 HH:MM, in
 *   the viewer's local time. The caller passes `nowMs` so view models stay pure.
 * - Durations keep the two largest units (「3 天 4 小时」, 「4 小时 5 分钟」); under a minute reads 「不到 1 分钟」.
 * - Platform names follow the contract enum; `other` reads 「其他系统」.
 */

const DAY_MS = 86_400_000;

function clock(date: Date): string {
  return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
}

function dayStart(date: Date): number {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}

export function formatWhen(atMs: number, nowMs: number): string {
  const at = new Date(atMs);
  const days = Math.round((dayStart(new Date(nowMs)) - dayStart(at)) / DAY_MS);
  if (days === 0) return `今天 ${clock(at)}`;
  if (days === 1) return `昨天 ${clock(at)}`;
  return `${at.getMonth() + 1}月${at.getDate()}日 ${clock(at)}`;
}

export function formatDate(atMs: number): string {
  const at = new Date(atMs);
  return `${at.getMonth() + 1}月${at.getDate()}日`;
}

export function formatDuration(ms: number): string {
  const minutes = Math.floor(Math.max(0, ms) / 60_000);
  const days = Math.floor(minutes / 1440);
  const hours = Math.floor((minutes % 1440) / 60);
  const rest = minutes % 60;
  if (days > 0) return hours > 0 ? `${days} 天 ${hours} 小时` : `${days} 天`;
  if (hours > 0) return rest > 0 ? `${hours} 小时 ${rest} 分钟` : `${hours} 小时`;
  return rest > 0 ? `${rest} 分钟` : '不到 1 分钟';
}

const PLATFORM_LABELS: Record<string, string> = { macos: 'macOS', linux: 'Linux', windows: 'Windows', other: '其他系统' };

export function platformLabel(platform: string): string {
  return PLATFORM_LABELS[platform] ?? '其他系统';
}

export function formatTimestamp(value: string | number | null): string {
  if (value === null) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString();
}
