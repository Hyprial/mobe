/**
 * Decision record (#2237, 2026-12-23):
 * - An Agent whose harness needs claude-agent-sdk can wait for a download of about 140 MB. The daemon stores such an
 *   Agent as failed before the download begins, so its `startupFailure` alone does not say that the start failed.
 * - The daemon's sentence is shown as it is, up to the hint for the CLI; a category is added when it is Chinese words
 *   only. No other part of a message passes, so no address, path or credential can.
 * - A sentence beginning with 「正在」 is a running download. It is never shown as a failed start.
 * - Only this cause has its own words. Every other start failure keeps the general sentence (#2238).
 */
import type { AgentDirectoryRow } from '.';

const SENTENCE = /(?:正在(?:下载|检查)依赖|下载依赖|上次启动时依赖) claude-agent-sdk[^：；\n]*/;
const CATEGORY = /^：[\u4e00-\u9fff]{2,12}(?=；|$)/;
const OLD_SETTINGS = /^新设置(?:还没|未)生效，仍在使用旧设置/;

/** The daemon's sentence about the claude-agent-sdk download in `text`, or null. */
export function dependencyNote(text: unknown): string | null {
  if (typeof text !== 'string') return null;
  const match = SENTENCE.exec(text);
  if (!match) return null;
  const category = CATEGORY.exec(text.slice(match.index + match[0].length));
  return match[0] + (category?.[0] ?? '');
}

export function isDownloading(note: string | null): boolean {
  return note?.startsWith('正在') === true;
}

/** Whether the Agent comes up without another start by the user. */
export function startsByItself(note: string | null): boolean {
  return isDownloading(note) && !note?.includes('再次启动');
}

/** What the download means for an Agent that is not running, or null. */
export function startNoteOf(row: Pick<AgentDirectoryRow, 'runState' | 'startupFailure'>): string | null {
  if (row.runState.runtime === 'online') return null;
  return dependencyNote(row.startupFailure?.message) ?? dependencyNote(row.runState.runtimeDetail);
}

/** A member the daemon calls failed although it waits for its download or still runs with its old settings. */
export function memberWhileWaiting(lastError: string | null | undefined): 'starting' | 'online' | null {
  if (!lastError) return null;
  if (OLD_SETTINGS.test(lastError)) return 'online';
  return startsByItself(dependencyNote(lastError)) ? 'starting' : null;
}
