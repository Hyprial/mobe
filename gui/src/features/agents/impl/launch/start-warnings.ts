/**
 * Decision record (issues #2874, 2026-12-24, and #2930, 2026-12-25):
 * - `agent.start` returns its warnings as English sentences without a code. Two of them have a Chinese text: the
 *   sentence below, recognised by an exact match, and a Codex that is too old, read by `codexVersionText`. Every other
 *   warning stays unshown as before.
 * - The daemon owns the English text (`CLAUDE_NOT_WOKEN_NOTICE` in `agent_start/orchestrator.py`);
 *   `tests/features/agents/agents-start-warnings.test.ts` fails when the two differ.
 * - All three ways to start (the panel switch, start after creation, first start of the main Agent) call
 *   `notifyStartWarnings`. The tone is `warning` because such a toast stays until the user closes it, also after the
 *   page changes; the usual result of the start is a separate message and does not change.
 * - The text starts with the name of the Agent, because the user may be looking at another one by then. Callers take
 *   that name when they send the request and also call this when their page is gone; `identity` keeps an answer that
 *   comes after an account change out of the next account. The contract sets no limit for a name, so a long one is
 *   shortened here and the notice stays small.
 */
import type { Notify } from '../../../../components/notifications';
import { codexVersionText } from '../api/codex-version';

export const CLAUDE_NOT_WOKEN_NOTICE =
  'This Agent runs in a terminal with a Magpie model, so new messages do not wake it by themselves: '
  + 'type in the terminal. To receive messages automatically, run it in the background.';

const NAME_LIMIT = 40;

const CLAUDE_NOT_WOKEN_TEXT =
  ' 在终端里用 Magpie 模型，新消息不会自动叫醒它，需要在终端里输入；要自动收消息，请用后台方式。';

function shortName(name: string): string {
  const characters = Array.from(name);
  return characters.length > NAME_LIMIT ? characters.slice(0, NAME_LIMIT - 1).join('') + '…' : name;
}

export function notifyStartWarnings(
  warnings: readonly string[] | undefined, name: string, notify: Notify, identity?: string | null,
): void {
  const oldCodex = warnings?.map(codexVersionText).find((text) => text !== null);
  const texts = [
    ...(warnings?.includes(CLAUDE_NOT_WOKEN_NOTICE) ? [CLAUDE_NOT_WOKEN_TEXT] : []),
    ...(oldCodex ? [` 用的 ${oldCodex}`] : []),
  ];
  for (const text of texts) {
    notify({ tone: 'warning', text: shortName(name) + text, ...(identity ? { identity } : {}) });
  }
}
