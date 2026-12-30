// Cross-end envelope contract tests for experiments/pwa-webrtc/core/browser/protocol.mjs.
//
// Public API under test: signEnvelope(privateKey, fields) and
// verifyEnvelope(publicKey, envelope, expected). Keys are WebCrypto Ed25519
// CryptoKeys generated per run; every identity and business value is
// synthetic, nothing is persisted, no RTC stack and no network is used.
//
// Frozen contract (TDD brief plus pwa-webrtc-host-brief.md, 2026-12-30):
//   envelope fields: kind, mode, session, epoch, target, browserKey, hostKey,
//     browserNonce, hostNonce, expires, prior, sdp; the signer adds the
//     lowercase hex `signature`. kind is hello/challenge/offer/answer, mode is
//     new/restart, blank values are "", session and both nonces are 16 byte
//     lowercase hex, epoch is a positive integer, expires is a Unix
//     millisecond integer, SDP is present exactly on offer/answer.
//   transcript: UTF8 JSON array ['pwa-rtc-v1', kind, mode, session, epoch,
//     target, browserKey, hostKey, browserNonce, hostNonce, expires, prior,
//     SHA256(sdp)] with SHA256 rendered as lowercase hex.
//   chain: hello -> challenge (prior = SHA256(hello.signature)) -> offer
//     (prior = SHA256(challenge.signature)) -> answer (prior =
//     SHA256(offer.signature)), same session/epoch/expires throughout.
//   verifyEnvelope returns a Promise, resolves to the original envelope and
//     throws on failure; it checks that every field present in `expected`
//     is strictly equal, that `expires` is currently valid and at most 60 s
//     ahead, and that an envelope carrying SDP yields exactly one well formed
//     SHA-256 fingerprint.
//
// The three failure classes are kept in separate suites on purpose:
//   A. signature invalid: wrong key, forged signature, tampered signed bytes.
//   B. signature valid but identity fields differ from what this connection
//      pinned (stale epoch, replayed session, broken prior linkage).
//   C. signature valid but the peer's DTLS certificate does not match the
//      signed SDP fingerprint: only the protocol half is testable here and it
//      lives in fingerprint.test.mjs; the real RTC/DTLS gate (including the
//      PWA_TEST_BAD_ANSWER=fingerprint host mode) is the main agent's
//      integration test and is NOT covered by this file.
// Every negative case carries a positive control on the same envelope so a
// rejection can be attributed to the intended gate: a suite where
// verifyEnvelope always throws would otherwise look perfectly red/green.
//
// Construction rule requested by the coordinator: envelopes that violate the
// field contract are built with an independent node:crypto Ed25519 signature
// over the independently computed transcript, never by asking signEnvelope to
// sign invalid input. Tamper cases in suite A keep every mutated field
// structurally valid (mode new -> restart, kind offer -> answer, fresh 16 byte
// hex nonces, in-window expires, well formed SDP), so their rejection can only
// come from signature verification and not from field validation.
//
// Deliberately unpinned (coordinator may rule otherwise):
//   exact boundary instants (expires == now, expires == now + 60 s) cannot be
//     tested without a clock parameter, so wide margins are used instead;
//   case tolerance of the `sha-256` token and of incoming signature hex;
//   hex-shape enforcement of session/nonces and the consume-once handshake
//     state machine belong to the callers, not to these unit tests;
//   the transcript encoding of a blank SDP is only exercised through
//     sign/verify self consistency plus tamper rejection.

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { signEnvelope, verifyEnvelope } from '../browser/protocol.mjs';
import {
  ENVELOPE_FIELDS,
  PINNED_FIELDS,
  externalSignature,
  externalVerify,
  externallySigned,
  helloFields,
  identities,
  mustReject,
  mustResolvePromise,
  offerFields,
  pinnedExpected,
  randomHex,
  sdpFor,
  sha256Hex,
  swapFingerprint,
  syntheticCertificate,
  transcriptFor,
} from './helpers.mjs';

async function signedOffer(overrides = {}) {
  const { browser, host } = await identities();
  const sdp = sdpFor(syntheticCertificate('browser-1'));
  const fields = offerFields({ browser, host, sdp, ...overrides });
  const envelope = await signEnvelope(browser.privateKey, fields);
  return { envelope, fields, sdp };
}

describe('transcript and signature shape', () => {
  it('signs exactly the frozen transcript (independent node:crypto verification)', async () => {
    const { browser } = await identities();
    const { envelope, fields } = await signedOffer();
    const signature = Buffer.from(envelope.signature, 'hex');
    assert.equal(signature.length, 64);
    assert.match(envelope.signature, /^[0-9a-f]{128}$/);
    const transcript = transcriptFor(fields);
    assert.equal(externalVerify(browser, transcript, signature), true);
    const withRawSdp = JSON.stringify([
      'pwa-rtc-v1',
      fields.kind,
      fields.mode,
      fields.session,
      fields.epoch,
      fields.target,
      fields.browserKey,
      fields.hostKey,
      fields.browserNonce,
      fields.hostNonce,
      fields.expires,
      fields.prior,
      fields.sdp,
    ]);
    assert.equal(externalVerify(browser, withRawSdp, signature), false, 'raw SDP control');
    const reordered = JSON.stringify([
      'pwa-rtc-v1',
      fields.mode,
      fields.kind,
      fields.session,
      fields.epoch,
      fields.target,
      fields.browserKey,
      fields.hostKey,
      fields.browserNonce,
      fields.hostNonce,
      fields.expires,
      fields.prior,
      sha256Hex(fields.sdp),
    ]);
    assert.equal(externalVerify(browser, reordered, signature), false, 'field order control');
    const prettyPrinted = JSON.stringify(JSON.parse(transcript), null, 2);
    assert.equal(externalVerify(browser, prettyPrinted, signature), false, 'whitespace control');
    const otherDomain = transcript.replace('pwa-rtc-v1', 'pwa-rtc-v2');
    assert.equal(externalVerify(browser, otherDomain, signature), false, 'domain separator control');
  });

  it('returns every signed field plus the signature', async () => {
    const { envelope, fields } = await signedOffer();
    for (const key of ENVELOPE_FIELDS) {
      assert.deepEqual(envelope[key], fields[key], `field ${key}`);
    }
    assert.equal(typeof envelope.signature, 'string');
  });

  it('covers the host-signed answer direction with the same transcript rule', async () => {
    const { host } = await identities();
    const { fields } = await signedOffer();
    const answerFields = { ...fields, kind: 'answer' };
    const envelope = await signEnvelope(host.privateKey, answerFields);
    const signature = Buffer.from(envelope.signature, 'hex');
    assert.equal(externalVerify(host, transcriptFor(answerFields), signature), true);
    const resolved = await mustResolvePromise(
      () => verifyEnvelope(host.publicKey, envelope, pinnedExpected(answerFields)),
      'answer',
    );
    assert.strictEqual(resolved, envelope);
  });

  it('accepts restart as a legal mode variant in both directions', async () => {
    const { browser, host } = await identities();
    const offer = await signedOffer({ mode: 'restart' });
    const resolved = await mustResolvePromise(
      () => verifyEnvelope(browser.publicKey, offer.envelope, pinnedExpected(offer.fields)),
      'restart offer',
    );
    assert.strictEqual(resolved, offer.envelope);
    const answerFields = { ...offer.fields, kind: 'answer' };
    const answer = await signEnvelope(host.privateKey, answerFields);
    await mustResolvePromise(() => verifyEnvelope(host.publicKey, answer, { mode: 'restart' }), 'restart answer');
  });

  it('accepts an envelope produced by an external signer (cross-end vector)', async () => {
    const { browser } = await identities();
    const { fields } = await signedOffer();
    const envelope = externallySigned(browser, fields);
    const resolved = await mustResolvePromise(
      () => verifyEnvelope(browser.publicKey, envelope, pinnedExpected(fields)),
      'external signer',
    );
    assert.strictEqual(resolved, envelope);
  });

  it('verifyEnvelope returns a Promise resolving to the original envelope', async () => {
    const { browser } = await identities();
    const { envelope, fields } = await signedOffer();
    const resolved = await mustResolvePromise(
      () => verifyEnvelope(browser.publicKey, envelope, pinnedExpected(fields)),
      'valid offer',
    );
    assert.strictEqual(resolved, envelope);
  });

  it('verifies a full hello/challenge/offer/answer chain linked by prior', async () => {
    const { browser, host } = await identities();
    const base = helloFields({ browser, host });
    const hello = await signEnvelope(browser.privateKey, base);
    const challengeFields = {
      ...base,
      kind: 'challenge',
      hostNonce: randomHex(16),
      prior: sha256Hex(hello.signature),
    };
    const challenge = await signEnvelope(host.privateKey, challengeFields);
    const offerFieldsForChain = {
      ...challengeFields,
      kind: 'offer',
      prior: sha256Hex(challenge.signature),
      sdp: sdpFor(syntheticCertificate('chain-browser')),
    };
    const offer = await signEnvelope(browser.privateKey, offerFieldsForChain);
    const answerFields = {
      ...offerFieldsForChain,
      kind: 'answer',
      prior: sha256Hex(offer.signature),
      sdp: sdpFor(syntheticCertificate('chain-host')),
    };
    const answer = await signEnvelope(host.privateKey, answerFields);
    const chainIds = {
      session: base.session,
      epoch: base.epoch,
      target: base.target,
      browserKey: base.browserKey,
      hostKey: base.hostKey,
      browserNonce: base.browserNonce,
      hostNonce: challengeFields.hostNonce,
      expires: base.expires,
      mode: 'new',
    };
    const steps = [
      ['hello', browser.publicKey, hello, { ...chainIds, kind: 'hello', hostNonce: '', prior: '', sdp: '' }],
      ['challenge', host.publicKey, challenge, { ...chainIds, kind: 'challenge', prior: sha256Hex(hello.signature), sdp: '' }],
      ['offer', browser.publicKey, offer, { ...chainIds, kind: 'offer', prior: sha256Hex(challenge.signature) }],
      ['answer', host.publicKey, answer, { ...chainIds, kind: 'answer', prior: sha256Hex(offer.signature) }],
    ];
    for (const [name, key, envelope, expected] of steps) {
      const resolved = await mustResolvePromise(() => verifyEnvelope(key, envelope, expected), name);
      assert.strictEqual(resolved, envelope, name);
    }
    const relinked = await signEnvelope(browser.privateKey, {
      ...offerFieldsForChain,
      prior: sha256Hex('some other handshake'),
    });
    await mustReject(
      () => verifyEnvelope(browser.publicKey, relinked, { ...chainIds, kind: 'offer', prior: sha256Hex(challenge.signature) }),
      'offer not linked to this challenge',
    );
  });
});

describe('A. signature invalid', () => {
  it('rejects verification under a different public key', async () => {
    const { browser, attacker } = await identities();
    const { envelope, fields } = await signedOffer();
    const expected = pinnedExpected(fields);
    const resolved = await mustResolvePromise(() => verifyEnvelope(browser.publicKey, envelope, expected), 'control');
    assert.strictEqual(resolved, envelope);
    await mustReject(() => verifyEnvelope(attacker.publicKey, envelope, expected), 'wrong key');
  });

  it('rejects a signature made by another key over identical fields', async () => {
    const { browser, attacker } = await identities();
    const { fields } = await signedOffer();
    const forged = externallySigned(attacker, fields);
    const genuine = externallySigned(browser, fields);
    await mustResolvePromise(() => verifyEnvelope(browser.publicKey, genuine, {}), 'control');
    await mustReject(() => verifyEnvelope(browser.publicKey, forged, {}), 'forged signature');
  });

  it('rejects tampering of every signed field while the untouched control passes', async (t) => {
    const { browser, attacker } = await identities();
    const { envelope, fields, sdp } = await signedOffer();
    await mustResolvePromise(() => verifyEnvelope(browser.publicKey, envelope, {}), 'control');
    const mutations = {
      kind: 'answer',
      mode: 'restart',
      session: randomHex(16),
      epoch: fields.epoch + 1,
      target: 'synthetic-other',
      browserKey: attacker.publicHex,
      hostKey: attacker.publicHex,
      browserNonce: randomHex(16),
      hostNonce: randomHex(16),
      expires: fields.expires - 10_000,
      prior: sha256Hex('attacker controlled prior'),
      sdp: swapFingerprint(sdp, syntheticCertificate('attacker')),
    };
    for (const key of ENVELOPE_FIELDS) {
      await t.test(`tampered ${key}`, async () => {
        const tampered = { ...envelope, [key]: mutations[key] };
        assert.notDeepEqual(tampered[key], envelope[key]);
        if (key === 'expires') {
          assert.ok(tampered.expires > Date.now(), 'tampered expiry stays valid');
          assert.ok(tampered.expires - Date.now() <= 60_000, 'tampered expiry stays inside the 60 s window');
        }
        if (key === 'sdp') {
          assert.match(tampered.sdp, /a=fingerprint:sha-256 [0-9A-F]{2}:/, 'tampered SDP stays well formed');
        }
        await mustReject(() => verifyEnvelope(browser.publicKey, tampered, {}), `tampered ${key}`);
      });
    }
  });

  it('rejects malformed signature encodings', async (t) => {
    const { browser } = await identities();
    const { envelope } = await signedOffer();
    await mustResolvePromise(() => verifyEnvelope(browser.publicKey, envelope, {}), 'control');
    const cases = {
      missing: undefined,
      empty: '',
      nonHex: 'zz'.repeat(64),
      short: envelope.signature.slice(0, 126),
      long: `${envelope.signature}00`,
      nonString: 42,
      random: randomHex(64),
    };
    for (const [name, signature] of Object.entries(cases)) {
      await t.test(name, async () => {
        await mustReject(() => verifyEnvelope(browser.publicKey, { ...envelope, signature }, {}), name);
      });
    }
  });

  it('rejects non-envelope inputs and an unusable public key', async (t) => {
    const { browser } = await identities();
    const { envelope } = await signedOffer();
    for (const [name, value] of Object.entries({ null: null, string: 'envelope', array: [], number: 7 })) {
      await t.test(`envelope ${name}`, async () => {
        await mustReject(() => verifyEnvelope(browser.publicKey, value, {}), name);
      });
    }
    await t.test('null public key', async () => {
      await mustReject(() => verifyEnvelope(null, envelope, {}), 'null key');
    });
  });
});

describe('B. signature valid but identity mismatch', () => {
  it('rejects each pinned field mismatch and accepts the matching control', async (t) => {
    const { browser, attacker } = await identities();
    const { envelope, fields } = await signedOffer();
    const expected = pinnedExpected(fields);
    const resolved = await mustResolvePromise(() => verifyEnvelope(browser.publicKey, envelope, expected), 'control');
    assert.strictEqual(resolved, envelope);
    const wrong = {
      kind: 'answer',
      mode: 'restart',
      session: randomHex(16),
      epoch: fields.epoch + 1,
      target: 'synthetic-other',
      browserKey: attacker.publicHex,
      hostKey: attacker.publicHex,
      browserNonce: randomHex(16),
      hostNonce: randomHex(16),
    };
    for (const key of PINNED_FIELDS) {
      await t.test(`mismatched ${key}`, async () => {
        await mustReject(() => verifyEnvelope(browser.publicKey, envelope, { ...expected, [key]: wrong[key] }), key);
      });
    }
  });

  it('rejects a replayed handshake from an older epoch', async () => {
    const { browser } = await identities();
    const { envelope, fields } = await signedOffer({ epoch: 6 });
    const stale = pinnedExpected(fields);
    await mustResolvePromise(() => verifyEnvelope(browser.publicKey, envelope, stale), 'same-epoch control');
    await mustReject(
      () => verifyEnvelope(browser.publicKey, envelope, { ...stale, epoch: 7 }),
      'stale epoch against the current generation',
    );
  });

  it('rejects a replayed handshake from a previous session or challenge', async () => {
    const { browser } = await identities();
    const { envelope, fields } = await signedOffer();
    const expected = pinnedExpected(fields);
    await mustReject(
      () => verifyEnvelope(browser.publicKey, envelope, { ...expected, session: randomHex(16) }),
      'previous session id',
    );
    await mustReject(
      () => verifyEnvelope(browser.publicKey, envelope, { ...expected, browserNonce: randomHex(16) }),
      'previous browser challenge',
    );
    await mustReject(
      () => verifyEnvelope(browser.publicKey, envelope, { ...expected, target: 'synthetic-other' }),
      'different target',
    );
  });

  it('compares expected fields strictly, not by coercion', async () => {
    const { browser } = await identities();
    const { envelope, fields } = await signedOffer();
    await mustReject(
      () => verifyEnvelope(browser.publicKey, envelope, { epoch: String(fields.epoch) }),
      'epoch as string',
    );
    await mustReject(
      () => verifyEnvelope(browser.publicKey, envelope, { expires: String(fields.expires) }),
      'expires as string',
    );
  });

  it('never lets an expected key that the envelope lacks pass silently', async () => {
    const { browser } = await identities();
    const { envelope } = await signedOffer();
    await mustReject(() => verifyEnvelope(browser.publicKey, envelope, { sesson: 'typo' }), 'unknown expected key');
  });

  it('accepts a valid envelope with no pinned fields', async () => {
    const { browser } = await identities();
    const { envelope } = await signedOffer();
    const resolved = await mustResolvePromise(() => verifyEnvelope(browser.publicKey, envelope, {}), 'empty expected');
    assert.strictEqual(resolved, envelope);
  });

  it('lets the caller pin the exact SDP bytes', async () => {
    const { browser } = await identities();
    const { envelope, sdp } = await signedOffer();
    await mustResolvePromise(() => verifyEnvelope(browser.publicKey, envelope, { sdp }), 'same SDP');
    await mustReject(
      () => verifyEnvelope(browser.publicKey, envelope, { sdp: sdpFor(syntheticCertificate('other')) }),
      'different SDP',
    );
  });
});

describe('expires window (independently signed envelopes)', () => {
  it('rejects an expired envelope whose signature is valid', async () => {
    const { browser, host } = await identities();
    const sdp = sdpFor(syntheticCertificate('browser-1'));
    const expiredFields = offerFields({ browser, host, sdp, expires: Date.now() - 5_000 });
    await mustReject(() => verifyEnvelope(browser.publicKey, externallySigned(browser, expiredFields), {}), 'expired');
    const freshFields = { ...expiredFields, expires: Date.now() + 30_000 };
    await mustResolvePromise(
      () => verifyEnvelope(browser.publicKey, externallySigned(browser, freshFields), {}),
      'fresh control',
    );
  });

  it('rejects expires further than 60 seconds in the future', async () => {
    const { browser, host } = await identities();
    const sdp = sdpFor(syntheticCertificate('browser-1'));
    const farFields = offerFields({ browser, host, sdp, expires: Date.now() + 120_000 });
    await mustReject(() => verifyEnvelope(browser.publicKey, externallySigned(browser, farFields), {}), 'two minutes ahead');
    const insideFields = { ...farFields, expires: Date.now() + 55_000 };
    await mustResolvePromise(
      () => verifyEnvelope(browser.publicKey, externallySigned(browser, insideFields), {}),
      '55 s control',
    );
  });

  it('rejects a non numeric expires', async (t) => {
    const { browser, host } = await identities();
    const { fields } = await signedOffer();
    const cases = { string: String(fields.expires), null: null, text: 'soon', zero: 0, negative: -1 };
    for (const [name, expires] of Object.entries(cases)) {
      await t.test(name, async () => {
        const envelope = externallySigned(browser, { ...fields, expires });
        await mustReject(() => verifyEnvelope(browser.publicKey, envelope, {}), name);
      });
    }
  });
});

describe('envelope structure fails closed', () => {
  it('rejects an unsigned field added after signing', async () => {
    const { browser } = await identities();
    const { envelope } = await signedOffer();
    await mustResolvePromise(() => verifyEnvelope(browser.publicKey, envelope, {}), 'control');
    await mustReject(
      () => verifyEnvelope(browser.publicKey, { ...envelope, elevated: true }, {}),
      'unsigned extra field',
    );
  });

  it('rejects an envelope missing a signed field', async (t) => {
    const { browser } = await identities();
    const { envelope } = await signedOffer();
    for (const key of ['session', 'epoch', 'hostNonce']) {
      await t.test(key, async () => {
        const broken = { ...envelope };
        delete broken[key];
        await mustReject(() => verifyEnvelope(browser.publicKey, broken, {}), key);
      });
    }
  });

  it('rejects an SDP attached to a hello and an SDP stripped from an offer', async () => {
    const { browser, host } = await identities();
    const hello = await signEnvelope(browser.privateKey, helloFields({ browser, host }));
    await mustResolvePromise(() => verifyEnvelope(browser.publicKey, hello, {}), 'hello control');
    const withLateSdp = externallySigned(browser, { ...helloFields({ browser, host }), sdp: sdpFor(syntheticCertificate('late')) });
    await mustReject(() => verifyEnvelope(browser.publicKey, withLateSdp, {}), 'SDP on a hello');
    const stripped = externallySigned(browser, { ...(await signedOffer()).fields, sdp: '' });
    await mustReject(() => verifyEnvelope(browser.publicKey, stripped, {}), 'blank SDP on an offer');
  });

  it('rejects kinds and modes outside the double-end contract', async (t) => {
    const { browser } = await identities();
    const { fields } = await signedOffer();
    const cases = { kind: { kind: 'goodbye', sdp: '' }, mode: { mode: 'media' }, emptyMode: { mode: '' } };
    for (const [name, patch] of Object.entries(cases)) {
      await t.test(name, async () => {
        const envelope = externallySigned(browser, { ...fields, ...patch });
        await mustReject(() => verifyEnvelope(browser.publicKey, envelope, {}), name);
      });
    }
  });
});
