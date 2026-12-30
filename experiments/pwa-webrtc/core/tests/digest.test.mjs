// digest(text) tests for experiments/pwa-webrtc/core/browser/protocol.mjs.
//
// Contract: SHA-256 of the UTF-8 encoding of the input, rendered as lowercase
// hex. The two classic FIPS 180 vectors are hard coded, everything else is
// compared against node:crypto hashing UTF-8 text, so the expectation never
// comes from the module under test and never from a single-byte encoding such
// as latin1 (which would disagree with the brief for non ASCII input). digest
// may be synchronous or return a Promise, so every call is awaited; the
// transcript used by the envelope tests depends on this being exactly SHA-256
// lowercase hex, which is what makes the cross-end vectors in
// envelope.test.mjs meaningful.
//
// The NUL fixture is built with String.fromCharCode so that this source file
// contains no raw NUL or other raw control byte.

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { digest } from '../browser/protocol.mjs';
import { sha256Hex } from './helpers.mjs';

const NUL = String.fromCharCode(0);

describe('digest', () => {
  it('matches the published SHA-256 vectors', async () => {
    assert.equal(await digest(''), 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855');
    assert.equal(await digest('abc'), 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
  });

  it('hashes UTF-8 text exactly like node:crypto', async (t) => {
    const cases = {
      ascii: 'pwa-rtc-v1',
      cjk: '合成业务正文：你好，世界',
      emoji: 'pairing 🚀🔐 done',
      combining: 'é vs é',
      newlines: 'line one\r\nline two\nline three',
      nulAndControls: `a${NUL}b\tc`,
      sdpLike: 'a=fingerprint:sha-256 AA:BB:CC\r\na=setup:actpass\r\n',
    };
    for (const [name, text] of Object.entries(cases)) {
      await t.test(name, async () => {
        assert.equal(await digest(text), sha256Hex(text));
      });
    }
  });

  it('handles a long multi-byte UTF-8 input without truncation', async () => {
    const unit = 'pwa-rtc-v1|合成业务|🚀|a=fingerprint:sha-256 AA:BB|\r\n';
    const text = unit.repeat(Math.ceil((1024 * 1024) / unit.length));
    assert.ok(text.length > 1024 * 1024);
    assert.ok(Buffer.byteLength(text, 'utf8') > text.length, 'fixture really is multi-byte UTF-8');
    assert.equal(await digest(text), sha256Hex(text));
  });

  it('returns 64 lowercase hex characters', async () => {
    const value = await digest('mobe pwa rtc prototype');
    assert.match(value, /^[0-9a-f]{64}$/);
    assert.equal(value, value.toLowerCase());
  });

  it('is deterministic and sensitive to a one character change', async () => {
    const first = await digest('synthetic-session');
    assert.equal(await digest('synthetic-session'), first);
    assert.notEqual(await digest('synthetic-sessioN'), first);
    assert.notEqual(await digest('synthetic-session '), first);
    assert.notEqual(await digest('synthetic-sessio'), first);
  });
});
