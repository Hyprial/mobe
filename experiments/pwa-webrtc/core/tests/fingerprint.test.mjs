// SDP fingerprint extraction tests for experiments/pwa-webrtc/core/browser/protocol.mjs.
//
// Public API under test: fingerprint(sdp) returns the SHA-256 DTLS fingerprint
// as lowercase colon separated hex and throws when the SDP has no fingerprint,
// more than one, or a malformed one. All SDP text and certificate bytes are
// synthetic fixtures built here; no RTC stack is created.
//
// The fixtures imitate a browser data-only SDP (CRLF, uppercase hex, one
// m=application section) and a host-side variant with LF line endings. The
// expected strings are computed from the fixture bytes with node:crypto, not
// with the module under test, and the byte patterns include leading zero
// bytes so a parseInt-style conversion cannot silently drop digits.
//
// Suite C is the protocol half of "signature valid but certificate mismatch":
// verifyEnvelope can only prove that the SDP and its fingerprint were signed
// by the paired key, never that the certificate the peer really presents in
// DTLS is that fingerprint. What these tests pin is therefore (a) that
// envelope verification still succeeds in that situation, so the envelope
// layer is not mistaken for the DTLS gate, and (b) that the extracted
// fingerprint is a normalised, content dependent string whose equality with
// the peer certificate fingerprint is decidable by the caller. The real gate
// (browser and Rust Host actually refusing a mismatched DTLS certificate,
// including PWA_TEST_BAD_ANSWER=fingerprint) is the main agent's integration
// test and is NOT covered here.
//
// Left unpinned: case tolerance of the attribute and hash names, fingerprints
// at session versus media level, and whitespace other than the single space
// after the hash name.

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { fingerprint, signEnvelope, verifyEnvelope } from '../browser/protocol.mjs';
import {
  colonHex,
  fingerprintLine,
  identities,
  mustReject,
  mustResolvePromise,
  offerFields,
  pinnedExpected,
  sdpFor,
  sdpWith,
  syntheticCertificate,
} from './helpers.mjs';

describe('fingerprint extraction', () => {
  it('extracts a browser style uppercase fingerprint and lowercases it', async () => {
    const certificate = syntheticCertificate('browser-uppercase');
    const sdp = sdpFor(certificate, { upper: true, eol: '\r\n' });
    assert.match(sdp, /a=fingerprint:sha-256 [0-9A-F]{2}:/);
    assert.equal(await fingerprint(sdp), colonHex(certificate, { upper: false }));
  });

  it('accepts LF line endings and lowercase input', async () => {
    const certificate = syntheticCertificate('host-lf');
    const sdp = sdpFor(certificate, { upper: false, eol: '\n' });
    assert.equal(await fingerprint(sdp), colonHex(certificate, { upper: false }));
  });

  it('preserves leading zero bytes and single digit pairs', async () => {
    const bytes = Uint8Array.from({ length: 32 }, (_, index) => (index * 7) % 256);
    assert.equal(bytes[0], 0);
    assert.equal(bytes[1], 7);
    const expected = colonHex(bytes, { upper: false });
    assert.ok(expected.startsWith('00:07:0e:15:'));
    const sdp = sdpWith([fingerprintLine(bytes, { upper: true })]);
    assert.equal(await fingerprint(sdp), expected);
    assert.equal((await fingerprint(sdp)).length, 95);
  });

  it('returns exactly 32 lowercase hex pairs', async () => {
    const sdp = sdpFor(syntheticCertificate('shape'));
    const value = await fingerprint(sdp);
    assert.match(value, /^([0-9a-f]{2}:){31}[0-9a-f]{2}$/);
    assert.equal(value.split(':').length, 32);
  });

  it('throws when the SDP carries no fingerprint line', async (t) => {
    const certificate = syntheticCertificate('absent');
    const cases = {
      'no fingerprint attribute': sdpWith([]),
      'empty string': '',
      'fingerprint only inside another attribute': sdpWith([`a=x-pwa-note:${fingerprintLine(certificate)}`]),
      'fingerprint only inside the session name': `v=0\r\ns=${fingerprintLine(certificate)}\r\n`,
    };
    for (const [name, sdp] of Object.entries(cases)) {
      await t.test(name, async () => {
        await mustReject(() => fingerprint(sdp), name);
      });
    }
  });

  it('throws on ambiguous duplicate fingerprint lines', async (t) => {
    const first = syntheticCertificate('first');
    const second = syntheticCertificate('second');
    const cases = {
      'two different fingerprints': sdpWith([fingerprintLine(first), fingerprintLine(second)]),
      'two identical fingerprints': sdpWith([fingerprintLine(first), fingerprintLine(first)]),
      'uppercase and lowercase duplicates': sdpWith([
        fingerprintLine(first, { upper: true }),
        fingerprintLine(first, { upper: false }),
      ]),
    };
    for (const [name, sdp] of Object.entries(cases)) {
      await t.test(name, async () => {
        await mustReject(() => fingerprint(sdp), name);
      });
    }
  });

  it('throws for hash functions other than sha-256', async (t) => {
    const certificate = syntheticCertificate('hash');
    for (const hashName of ['sha-1', 'sha-224', 'sha-384', 'sha-512', 'md5']) {
      await t.test(hashName, async () => {
        await mustReject(() => fingerprint(sdpFor(certificate, { hashName })), hashName);
      });
    }
  });

  it('throws on malformed fingerprint values', async (t) => {
    const good = colonHex(syntheticCertificate('malformed'));
    const pairs = good.split(':');
    const cases = {
      '31 pairs': pairs.slice(0, 31).join(':'),
      '33 pairs': [...pairs, 'ab'].join(':'),
      'non hex characters': `zz:${pairs.slice(1).join(':')}`,
      'single digit pair': `a:${pairs.slice(1).join(':')}`,
      'three digit pair': `abc:${pairs.slice(1).join(':')}`,
      'missing colons': good.replaceAll(':', ''),
      'trailing garbage': `${good} extra`,
      'trailing colon': `${good}:`,
      'empty value': '',
      'only whitespace': ' ',
    };
    for (const [name, value] of Object.entries(cases)) {
      await t.test(name, async () => {
        await mustReject(() => fingerprint(sdpWith([`a=fingerprint:sha-256 ${value}`])), name);
      });
    }
    await t.test('no space after the hash name', async () => {
      await mustReject(() => fingerprint(sdpWith([`a=fingerprint:sha-256${good}`])), 'missing space');
    });
  });

  it('throws for non string input', async (t) => {
    const cases = { null: null, undefined: undefined, number: 42, bytes: new Uint8Array(4) };
    for (const [name, value] of Object.entries(cases)) {
      await t.test(name, async () => {
        await mustReject(() => fingerprint(value), name);
      });
    }
  });
});

describe('C. signature valid but DTLS certificate mismatch (protocol half)', () => {
  it('envelope verification succeeds while the peer certificate differs', async () => {
    const { browser, host } = await identities();
    const signedCertificate = syntheticCertificate('signed-browser-certificate');
    const presentedCertificate = syntheticCertificate('presented-dtls-certificate');
    const fields = offerFields({ browser, host, sdp: sdpFor(signedCertificate) });
    const envelope = await signEnvelope(browser.privateKey, fields);
    const resolved = await mustResolvePromise(
      () => verifyEnvelope(browser.publicKey, envelope, pinnedExpected(fields)),
      'signature and identity are valid',
    );
    assert.strictEqual(resolved, envelope);
    const signedFingerprint = await fingerprint(envelope.sdp);
    assert.equal(signedFingerprint, colonHex(signedCertificate, { upper: false }));
    const presentedFingerprint = colonHex(presentedCertificate, { upper: false });
    assert.notEqual(signedFingerprint, presentedFingerprint, 'a different certificate must compare unequal');
    const extractedForPresented = await fingerprint(sdpFor(presentedCertificate));
    assert.notEqual(extractedForPresented, signedFingerprint, 'extraction depends on SDP content');
  });

  it('normalises both hex cases to one comparable string', async () => {
    const certificate = syntheticCertificate('normalisation');
    const upper = await fingerprint(sdpFor(certificate, { upper: true, eol: '\r\n' }));
    const lower = await fingerprint(sdpFor(certificate, { upper: false, eol: '\n' }));
    assert.equal(upper, lower);
    assert.equal(upper, colonHex(certificate, { upper: false }));
  });
});
