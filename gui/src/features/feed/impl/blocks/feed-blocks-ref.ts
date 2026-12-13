/**
 * Decision record (conversation recap blocks #746, 2026-12-13):
 * - A share reference points directly at a live conversation block: `mobe://feed/<conversationId>/<blockId>`.
 * - These helpers recognise that shape so chat, search and feed can detect clickable references without guessing
 *   membership or organisation; resolution belongs solely to `feed.blocks.ref.resolve`.
 * - Matches inside prose strip trailing sentence punctuation and reject longer paths, queries, fragments and
 *   query-parameter values.
 */

const FEED_REF = /^mobe:\/\/feed\/[cg]\.[a-z2-7]{26}\/[^\s/?#]+$/;
const FEED_REF_IN_TEXT = /mobe:\/\/feed\/[cg]\.[a-z2-7]{26}\/[\x21-\x7e]+/g;
const TRAILING = /[.,!?;:)\]}>'"，。！？、；：”’）》】]+$/;

/** True when `text` is exactly one live-block feed reference. */
export function isFeedRef(text: string): boolean {
  return FEED_REF.test(text);
}

/** Every live-block feed reference inside `text`, in order, with its start offset. */
export function findFeedRefs(text: string): readonly { readonly ref: string; readonly index: number }[] {
  const found: { ref: string; index: number }[] = [];
  for (const match of text.matchAll(FEED_REF_IN_TEXT)) {
    if (match.index === undefined) continue;
    const before = match.index > 0 ? text[match.index - 1] : '';
    if (before && /[A-Za-z0-9:/=]/.test(before)) continue;
    const raw = match[0];
    const tail = raw.match(TRAILING)?.[0] ?? '';
    const ref = raw.slice(0, raw.length - tail.length);
    if (!FEED_REF.test(ref)) continue;
    found.push({ ref, index: match.index });
  }
  return found;
}
