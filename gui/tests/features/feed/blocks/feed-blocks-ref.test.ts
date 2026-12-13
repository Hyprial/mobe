import { describe, expect, it } from 'vitest';
import { findFeedRefs, isFeedRef } from '../../../../src/features/feed/impl/blocks/feed-blocks-ref';

const CONV_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const DIRECT_ID = 'c.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const BLOCK_ID = 'b.recapworkeraaaaaaaaaaaaaaa';
const REF = `mobe://feed/${CONV_ID}/${BLOCK_ID}`;
const DIRECT_REF = `mobe://feed/${DIRECT_ID}/recap:a.worker`;

describe('feed share references', () => {
  it('recognises the live-block shape mobe://feed/<conversationId>/<blockId>', () => {
    expect(isFeedRef(REF)).toBe(true);
    expect(isFeedRef(DIRECT_REF)).toBe(true);
  });

  it.each([
    ['legacy space post ref', 'mobe://space-mobe-dev/feed/p.releasesharedaaaaaaaaaaaaa'],
    ['http link', 'https://example.com/post/1'],
    ['loopback link', `http://127.0.0.1:4173/feed/${BLOCK_ID}`],
    ['prototype hash', '#mobe-post=eyJpZCI6MX0'],
    ['old feed-link hash', '#feed-link=p.releasesharedaaaaaaaaaaaaa'],
    ['organisation invitation', 'mobe://join#abcdef'],
    ['invalid conversation prefix', `mobe://feed/x.5nwm5tv7i6fkxiryphjufinzvu/${BLOCK_ID}`],
    ['short conversation id', `mobe://feed/g.short/${BLOCK_ID}`],
    ['upper-case conversation id', `mobe://feed/${CONV_ID.toUpperCase()}/${BLOCK_ID}`],
    ['digit outside base32 in conversation id', `mobe://feed/g.0aaaaaaaaaaaaaaaaaaaaaaaaa/${BLOCK_ID}`],
    ['missing block id', `mobe://feed/${CONV_ID}/`],
    ['extra path segment', `${REF}/extra`],
    ['trailing space', `${REF} `],
  ])('rejects a %s', (_name, text) => {
    expect(isFeedRef(text)).toBe(false);
  });

  it('finds every live-block reference inside text and skips legacy or prefixed refs', () => {
    const other = `mobe://feed/${DIRECT_ID}/b.otherblock123`;
    const legacy = 'mobe://space-mobe-dev/feed/p.releasesharedaaaaaaaaaaaaa';
    const text = `看这条 ${REF}，还有（${other}）与 ${legacy} 和 x${REF}`;
    expect(findFeedRefs(text)).toEqual([
      { ref: REF, index: text.indexOf(REF) },
      { ref: other, index: text.indexOf(other) },
    ]);
  });

  it.each([
    ['a longer path', `${REF}/extra`],
    ['a query', `${REF}?x=1`],
    ['a fragment', `${REF}#frag`],
    ['a query parameter value', `https://evil.example/?u=${REF}`],
  ])('finds nothing in %s', (_name, text) => {
    expect(findFeedRefs(text)).toEqual([]);
  });

  it('still ends a reference at sentence punctuation', () => {
    const text = `见 ${REF}. 以及 ${REF}，再 ${REF}。`;
    expect(findFeedRefs(text).map((found) => found.ref)).toEqual([REF, REF, REF]);
  });
});
