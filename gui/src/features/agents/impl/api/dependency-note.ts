/**
 * Decision record (#2237, 2026-12-23):
 * - An Agent whose harness needs claude-agent-sdk can wait for a download of about 140 MB. The daemon stores such an
 *   Agent as failed before the download begins, so its `startupFailure` alone does not say that the start failed.
 * - The daemon's sentence is shown as it is, up to the hint for the CLI; a category is added when it is Chinese words
 *   only. No other part of a message passes, so no address, path or credential can.
 * - Whether an Agent is starting is told by `runState.starting`, that of a member by its phase, never by a sentence.
 * - A refused `agent.start` has only its sentence. `goesOn` reads there whether the download goes on, and decides only
 *   the tone of the answer: with other words the refusal is shown as a failed start.
 * - A stopped member is named before the sentence, with the command that starts it after it.
 * - Only this cause has its own words. Every other start failure keeps the general sentence (#2238).
 */
import type { AgentDirectoryRow } from '.';

const SENTENCE = /(?:成员 [^\s：；]+ 已停止：)?(?:正在(?:下载|检查)依赖|下载依赖|上次启动时依赖) claude-agent-sdk[^：；\n]*/;
const CATEGORY = /^：[\u4e00-\u9fff]{2,12}(?=；|$)/;

/** The daemon's sentence about the claude-agent-sdk download in `text`, or null. */
export function dependencyNote(text: unknown): string | null {
  if (typeof text !== 'string') return null;
  const match = SENTENCE.exec(text);
  if (!match) return null;
  const category = CATEGORY.exec(text.slice(match.index + match[0].length));
  return match[0] + (category?.[0] ?? '');
}

/** Whether a refused start was refused only because its download still goes on. */
export function goesOn(note: string | null): boolean {
  return note?.startsWith('正在') === true;
}

/** What the download means for an Agent that is not running, or null. */
export function startNoteOf(row: Pick<AgentDirectoryRow, 'runState' | 'startupFailure'>): string | null {
  if (row.runState.runtime === 'online') return null;
  return dependencyNote(row.startupFailure?.message) ?? dependencyNote(row.runState.runtimeDetail);
}
