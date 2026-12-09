/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.8, owner decision #40 revised, C §2.3):
 * - A share reference is the mobe-internal OrgFS read path `mobe://<spaceId>/feed/p.<26 base32>`. These
 *   functions only recognise that shape so other slices can make a pasted or shown reference clickable; they do
 *   not validate it and never read an organisation out of `spaceId`. Resolution belongs to `feed.ref.resolve`.
 * - The pattern is the contract's `^mobe://[^/\s]+/feed/p\.[a-z2-7]{26}$`; a match inside text must end at a
 *   character that cannot continue the post id, so a longer id is not cut to a valid-looking prefix.
 * - A match followed by `/ ? # _ -` is part of a longer path, query, fragment or name, and one after `=` is a
 *   parameter value inside another link; neither is a reference. Sentence punctuation still ends one.
 */

const FEED_REF = /^mobe:\/\/[^/\s]+\/feed\/p\.[a-z2-7]{26}$/;
const FEED_REF_IN_TEXT = /mobe:\/\/[^/\s]+\/feed\/p\.[a-z2-7]{26}(?![A-Za-z0-9/?#_-])/g;

/** True when `text` is exactly one feed share reference. */
export function isFeedRef(text: string): boolean {
  return FEED_REF.test(text);
}

/** Every feed share reference inside `text`, in order, with its start offset. */
export function findFeedRefs(text: string): readonly { readonly ref: string; readonly index: number }[] {
  const found: { ref: string; index: number }[] = [];
  for (const match of text.matchAll(FEED_REF_IN_TEXT)) {
    if (match.index === undefined) continue;
    const before = match.index > 0 ? text[match.index - 1] : '';
    if (before && /[A-Za-z0-9:/=]/.test(before)) continue;
    found.push({ ref: match[0], index: match.index });
  }
  return found;
}
