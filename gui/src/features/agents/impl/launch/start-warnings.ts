/**
 * Decision record (issue #2930, 2026-12-25; #2464 hc-only):
 * - `agent.start` returns its warnings as English sentences without a code. A Codex that is too old is read by
 *   `codexVersionText` and turned into a Chinese warning toast; every other warning stays unshown. The earlier
 *   `CLAUDE_NOT_WOKEN_NOTICE` warning was removed on hc-only (#2464).
 * - The tone is `warning` because such a toast stays until the user closes it, also after the page changes; the usual
 *   result of the start is a separate message and does not change.
 * - The text starts with the name of the Agent, because the user may be looking at another one by then. Callers take
 *   that name when they send the request and also call this when their page is gone; `identity` keeps an answer that
 *   comes after an account change out of the next account. The contract sets no limit for a name, so a long one is
 *   shortened here and the notice stays small.
 */
import type { Notify } from '../../../../components/notifications';
import { codexVersionText } from '../api/codex-version';

const NAME_LIMIT = 40;

function shortName(name: string): string {
  const characters = Array.from(name);
  return characters.length > NAME_LIMIT ? characters.slice(0, NAME_LIMIT - 1).join('') + '…' : name;
}

export function notifyStartWarnings(
  warnings: readonly string[] | undefined, name: string, notify: Notify, identity?: string | null,
): void {
  const oldCodex = warnings?.map(codexVersionText).find((text) => text !== null);
  if (!oldCodex) return;
  const input = {
    tone: 'warning' as const,
    text: `${shortName(name)} 用的 ${oldCodex}`,
    ...(identity ? { identity } : {}),
  };
  notify(input);
}
