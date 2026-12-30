// Shared synthetic fixtures for the pwa-webrtc protocol unit tests.
//
// Scope: experiments/pwa-webrtc prototype only. Every identity, key, nonce,
// session, target and business value is synthetic and generated in memory at
// run time. No private key byte is ever written to disk or into the repo, no
// network or production daemon is touched, and no RTC stack is started here.
//
// This file deliberately contains no import from the module under test: the
// oracles built here (transcript string, Ed25519 signature, SHA-256, framing
// bytes) are computed with node:crypto so that the tests check the frozen
// contract against an independent implementation instead of against the
// module's own idea of itself. Node's WebCrypto and node:crypto agree on
// Ed25519 on this machine (verified 2026-12-30, Node v26.13.1).
//
// Contract constants mirrored from the TDD brief (2026-12-30):
//   transcript = UTF8 JSON array
//     ['pwa-rtc-v1', kind, mode, session, epoch, target, browserKey, hostKey,
//      browserNonce, hostNonce, expires, prior, SHA256(sdp)]
//   frame      = u32 big-endian length prefix + payload, where the payload is
//                one type byte followed by up to 8 MiB of body, so legal
//                lengths are 1..=8 MiB+1 (8388609) and 8 MiB+2 is over-long;
//                transport slices <= 16 KiB, so an 8 MiB body always spans
//                many chunks (coordinator correction, 2026-12-30).
// The 1..=MAX length rule and the "reject on the header, never read the body"
// behaviour mirror crates/mobe-client-core/src/wire/frame.rs, which rejects
// len == 0 and len > MAX immediately. The framing layer does not interpret
// the type byte: it is delivered as the first payload byte, unchanged.

import {
  createHash,
  createPrivateKey,
  createPublicKey,
  randomBytes,
  sign as nodeSign,
  verify as nodeVerify,
  webcrypto,
} from 'node:crypto';
import assert from 'node:assert/strict';

export const { subtle } = webcrypto;

export const MAX_BODY_BYTES = 8 * 1024 * 1024;
export const MAX_FRAME_PAYLOAD = MAX_BODY_BYTES + 1;
export const MAX_CHUNK_BYTES = 16 * 1024;
export const FRAME_TYPE_JSON = 0x00;
export const FRAME_TYPE_BINARY = 0x01;
export const ENVELOPE_FIELDS = [
  'kind',
  'mode',
  'session',
  'epoch',
  'target',
  'browserKey',
  'hostKey',
  'browserNonce',
  'hostNonce',
  'expires',
  'prior',
  'sdp',
];
export const PINNED_FIELDS = [
  'kind',
  'mode',
  'session',
  'epoch',
  'target',
  'browserKey',
  'hostKey',
  'browserNonce',
  'hostNonce',
];

export function hex(bytes) {
  return Buffer.from(bytes).toString('hex');
}

export function sha256Hex(text) {
  return createHash('sha256').update(text, 'utf8').digest('hex');
}

export function sha256OfBytes(bytes) {
  return createHash('sha256').update(bytes).digest('hex');
}

export function randomHex(byteCount) {
  return hex(randomBytes(byteCount));
}

export function utf8(text) {
  return new TextEncoder().encode(text);
}

export function transcriptFor(fields) {
  return JSON.stringify([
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
    sha256Hex(fields.sdp),
  ]);
}

export function colonHex(bytes, { upper = true } = {}) {
  const text = hex(bytes);
  const pairs = text.match(/.{2}/g);
  const joined = pairs.join(':');
  return upper ? joined.toUpperCase() : joined;
}

export function syntheticCertificate(seed) {
  return createHash('sha256').update(`pwa-rtc synthetic certificate ${seed}`, 'utf8').digest();
}

const SDP_HEAD = [
  'v=0',
  'o=- 4611731400430051336 2 IN IP4 127.0.0.1',
  's=-',
  't=0 0',
  'a=group:BUNDLE 0',
  'a=extmap-allow-mixed',
  'a=msid-semantic: WMS',
  'm=application 9 UDP/DTLS/SCTP webrtc-datachannel',
  'c=IN IP4 0.0.0.0',
  'a=ice-ufrag:syntheticufrag01',
  'a=ice-pwd:syntheticicepwd0123456789abcd',
  'a=ice-options:trickle',
];

const SDP_TAIL = ['a=setup:actpass', 'a=mid:0', 'a=sctp-port:5000', 'a=max-message-size:262144'];

export function fingerprintLine(bytes, { upper = true, hashName = 'sha-256' } = {}) {
  return `a=fingerprint:${hashName} ${colonHex(bytes, { upper })}`;
}

export function sdpWith(middleLines, { eol = '\r\n' } = {}) {
  return [...SDP_HEAD, ...middleLines, ...SDP_TAIL].join(eol) + eol;
}

export function sdpFor(certificate, options = {}) {
  const { upper = true, hashName = 'sha-256', eol = '\r\n' } = options;
  return sdpWith([fingerprintLine(certificate, { upper, hashName })], { eol });
}

export function swapFingerprint(sdp, certificate) {
  return sdp.replace(/a=fingerprint:sha-256 [0-9A-Fa-f:]+/, fingerprintLine(certificate));
}

export async function makeIdentity(label) {
  const pair = await subtle.generateKey({ name: 'Ed25519' }, true, ['sign', 'verify']);
  const raw = new Uint8Array(await subtle.exportKey('raw', pair.publicKey));
  const spki = await subtle.exportKey('spki', pair.publicKey);
  const pkcs8 = await subtle.exportKey('pkcs8', pair.privateKey);
  return {
    label,
    privateKey: pair.privateKey,
    publicKey: pair.publicKey,
    publicHex: hex(raw),
    nodePublicKey: createPublicKey({ key: Buffer.from(spki), format: 'der', type: 'spki' }),
    nodePrivateKey: createPrivateKey({ key: Buffer.from(pkcs8), format: 'der', type: 'pkcs8' }),
  };
}

let sharedIdentities;

export function identities() {
  sharedIdentities ??= (async () => ({
    browser: await makeIdentity('browser'),
    host: await makeIdentity('host'),
    attacker: await makeIdentity('attacker'),
    secondBrowser: await makeIdentity('second-browser'),
  }))();
  return sharedIdentities;
}

export function externalSignature(identity, transcript) {
  return nodeSign(null, utf8(transcript), identity.nodePrivateKey);
}

export function externalVerify(identity, transcript, signatureBytes) {
  return nodeVerify(null, utf8(transcript), identity.nodePublicKey, signatureBytes);
}

export function offerFields({ browser, host, sdp, ...overrides }) {
  return {
    kind: 'offer',
    mode: 'new',
    session: randomHex(16),
    epoch: 7,
    target: 'synthetic-host',
    browserKey: browser.publicHex,
    hostKey: host.publicHex,
    browserNonce: randomHex(16),
    hostNonce: randomHex(16),
    expires: Date.now() + 30_000,
    prior: sha256Hex(`synthetic prior handshake ${randomHex(8)}`),
    sdp,
    ...overrides,
  };
}

export function helloFields({ browser, host, ...overrides }) {
  return {
    kind: 'hello',
    mode: 'new',
    session: randomHex(16),
    epoch: 7,
    target: 'synthetic-host',
    browserKey: browser.publicHex,
    hostKey: host.publicHex,
    browserNonce: randomHex(16),
    hostNonce: '',
    expires: Date.now() + 30_000,
    prior: '',
    sdp: '',
    ...overrides,
  };
}

export function externallySigned(identity, fields) {
  return { ...fields, signature: externalSignature(identity, transcriptFor(fields)).toString('hex') };
}

export function pinnedExpected(fields, keys = PINNED_FIELDS) {
  return Object.fromEntries(keys.map((key) => [key, fields[key]]));
}

export function patternedBytes(length, seed = 0) {
  const block = new Uint8Array(4096);
  for (let i = 0; i < block.length; i += 1) {
    block[i] = (i * 31 + seed * 17 + 7) & 0xff;
  }
  const out = new Uint8Array(length);
  for (let offset = 0; offset < length; offset += block.length) {
    out.set(block.subarray(0, Math.min(block.length, length - offset)), offset);
  }
  return out;
}

export function payloadFor(type, body) {
  const out = new Uint8Array(body.length + 1);
  out[0] = type;
  out.set(body, 1);
  return out;
}

export function manualFrame(payload) {
  const out = new Uint8Array(4 + payload.length);
  new DataView(out.buffer).setUint32(0, payload.length, false);
  out.set(payload, 4);
  return out;
}

export function headerForLength(length) {
  const out = new Uint8Array(4);
  new DataView(out.buffer).setUint32(0, length, false);
  return out;
}

export function* chunksOf(bytes, size) {
  for (let offset = 0; offset < bytes.length; offset += size) {
    yield bytes.subarray(offset, Math.min(offset + size, bytes.length));
  }
}

export function collector() {
  const frames = [];
  return { frames, onFrame: (frame) => frames.push(frame) };
}

export async function drain() {
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));
}

export async function ignoreFailure(fn) {
  try {
    await fn();
  } catch {
    return undefined;
  }
  return undefined;
}

export async function feed(decoder, chunks) {
  for (const chunk of chunks) {
    await decoder.push(chunk);
  }
  await drain();
}

export function assertBytesEqual(actual, expected, label) {
  assert.ok(actual instanceof Uint8Array, `${label}: expected a Uint8Array`);
  assert.equal(actual.byteLength, expected.byteLength, `${label}: byte length`);
  assert.equal(sha256OfBytes(actual), sha256OfBytes(expected), `${label}: content digest`);
}

export async function mustReject(fn, label) {
  let outcome;
  try {
    outcome = fn();
  } catch (error) {
    assert.ok(error != null, `${label}: threw ${error}`);
    return error;
  }
  if (outcome && typeof outcome.then === 'function') {
    await assert.rejects(Promise.resolve(outcome), undefined, `${label}: expected rejection`);
    return undefined;
  }
  assert.fail(`${label}: expected a throw or rejection, returned ${String(outcome)}`);
  return undefined;
}

export async function mustResolvePromise(fn, label) {
  let outcome;
  try {
    outcome = fn();
  } catch (error) {
    assert.fail(`${label}: threw synchronously instead of returning a Promise: ${error}`);
    return undefined;
  }
  assert.ok(outcome && typeof outcome.then === 'function', `${label}: expected a Promise`);
  return outcome;
}
