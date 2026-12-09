import { describe, expect, it } from 'vitest';
import { findFeedRefs, isFeedRef } from '../../../src/features/feed/impl/model/feed-ref';

const ID = 'p.releasesharedaaaaaaaaaaaaa';
const REF = `mobe://space-mobe-dev/feed/${ID}`;

describe('feed share references', () => {
  it('recognises the contract shape mobe://<spaceId>/feed/p.<26 base32>', () => {
    expect(ID.length).toBe(28);
    expect(isFeedRef(REF)).toBe(true);
  });

  it.each([
    ['http link', 'https://example.com/post/1'],
    ['loopback link', `http://127.0.0.1:4173/feed/${ID}`],
    ['prototype hash', '#mobe-post=eyJpZCI6MX0'],
    ['old feed-link hash', `#feed-link=${ID}`],
    ['organisation invitation', 'mobe://join#abcdef'],
    ['short post id', 'mobe://space-mobe-dev/feed/p.short'],
    ['upper-case post id', `mobe://space-mobe-dev/feed/${ID.toUpperCase()}`],
    ['digit outside base32', 'mobe://space-mobe-dev/feed/p.0aaaaaaaaaaaaaaaaaaaaaaaaa'],
    ['missing space', `mobe:///feed/${ID}`],
    ['trailing text', `${REF} `],
  ])('rejects a %s', (_name, text) => {
    expect(isFeedRef(text)).toBe(false);
  });

  it('finds every reference inside text and skips longer or prefixed ids', () => {
    const other = 'mobe://space-other-dev/feed/p.elsewhereaaaaaaaaaaaaaaaaa';
    const text = `看这条 ${REF}，还有（${other}）与 ${REF}a 和 xmobe://s/feed/${ID}`;
    expect(findFeedRefs(text)).toEqual([
      { ref: REF, index: text.indexOf(REF) },
      { ref: other, index: text.indexOf(other) },
    ]);
  });

  it.each([
    ['a longer path', `${REF}/extra`],
    ['a query', `${REF}?x=1`],
    ['a fragment', `${REF}#frag`],
    ['an underscore suffix', `${REF}_v2`],
    ['a hyphen suffix', `${REF}-v2`],
    ['a query parameter value', `https://evil.example/?u=${REF}`],
  ])('finds nothing in %s', (_name, text) => {
    expect(findFeedRefs(text)).toEqual([]);
  });

  it('still ends a reference at sentence punctuation', () => {
    const text = `见 ${REF}. 以及 ${REF}，再 ${REF}。`;
    expect(findFeedRefs(text).map((found) => found.ref)).toEqual([REF, REF, REF]);
  });
});
