const utf8 = new TextEncoder();
const fieldsOrder = ['kind', 'mode', 'session', 'epoch', 'target', 'browserKey', 'hostKey', 'browserNonce', 'hostNonce', 'expires', 'prior', 'sdp'];
export const chunkLimit = 16 * 1024;
export const frameLimit = 8 * 1024 * 1024 + 1;

export function hex(bytes) {
  return [...bytes].map(byte => byte.toString(16).padStart(2, '0')).join('');
}

export function unhex(text) {
  if (typeof text !== 'string' || text.length % 2 !== 0 || !/^[\da-f]+$/.test(text)) throw new Error('invalid hex');
  return Uint8Array.from(text.match(/../g), byte => Number.parseInt(byte, 16));
}

export function nonce() {
  return hex(crypto.getRandomValues(new Uint8Array(16)));
}

export async function digest(text) {
  return hex(new Uint8Array(await crypto.subtle.digest('SHA-256', utf8.encode(text))));
}

export function fingerprint(sdp) {
  const values = sdp.split(/\r?\n/).filter(line => /^a=fingerprint:/i.test(line));
  const match = values.length === 1 && /^a=fingerprint:sha-256 ((?:[\da-f]{2}:){31}[\da-f]{2})$/i.exec(values[0]);
  if (!match) throw new Error('invalid or ambiguous DTLS fingerprint');
  return match[1].toLowerCase();
}

function validateFields(fields) {
  for (const key of fieldsOrder) {
    const value = fields[key];
    if (key === 'epoch' || key === 'expires') {
      if (!Number.isSafeInteger(value) || value < 1) throw new Error(`invalid ${key}`);
    } else if (typeof value !== 'string' || value.length > (key === 'sdp' ? 48 * 1024 : 256)) {
      throw new Error(`invalid ${key}`);
    }
  }
  if (!['hello', 'challenge', 'offer', 'answer'].includes(fields.kind)) throw new Error('invalid handshake kind');
  if (!['new', 'restart'].includes(fields.mode)) throw new Error('invalid handshake mode');
  if (['offer', 'answer'].includes(fields.kind)) fingerprint(fields.sdp);
  else if (fields.sdp !== '') throw new Error('unexpected SDP');
}

async function transcript(fields) {
  return utf8.encode(JSON.stringify(['pwa-rtc-v1', ...fieldsOrder.slice(0, -1).map(key => fields[key]), await digest(fields.sdp)]));
}

export async function signEnvelope(privateKey, fields) {
  validateFields(fields);
  const payload = await transcript(fields);
  const signature = await crypto.subtle.sign('Ed25519', privateKey, payload);
  return { ...fields, signature: hex(new Uint8Array(signature)) };
}

export async function verifyEnvelope(publicKey, envelope, expected = {}) {
  if (!envelope || Object.keys(envelope).length !== fieldsOrder.length + 1) throw new Error('invalid envelope');
  validateFields(envelope);
  const now = Date.now();
  if (envelope.expires <= now || envelope.expires > now + 60_000) throw new Error('expired or invalid deadline');
  for (const [key, value] of Object.entries(expected)) {
    if (!Object.hasOwn(envelope, key) || envelope[key] !== value) throw new Error(`unexpected ${key}`);
  }
  if (!/^[\da-f]{128}$/.test(envelope.signature)) throw new Error('invalid signature');
  if (!await crypto.subtle.verify('Ed25519', publicKey, unhex(envelope.signature), await transcript(envelope))) {
    throw new Error('invalid signature');
  }
  return envelope;
}

export function encodeFrame(payload) {
  if (!(payload instanceof Uint8Array) || payload.byteLength < 1 || payload.byteLength > frameLimit) throw new Error('invalid frame length');
  const frame = new Uint8Array(payload.byteLength + 4);
  new DataView(frame.buffer).setUint32(0, payload.byteLength);
  frame.set(payload, 4);
  return frame;
}

export class FrameDecoder {
  #header = new Uint8Array(4);
  #headerLength = 0;
  #frame = null;
  #offset = 0;
  #failed = false;

  constructor(onFrame) {
    this.onFrame = onFrame;
  }

  get partial() {
    return this.#headerLength > 0 || this.#frame !== null;
  }

  push(chunk) {
    if (this.#failed) throw new Error('frame decoder retired');
    try {
      this.#consume(chunk);
    } catch (error) {
      this.#failed = true;
      this.#frame = null;
      throw error;
    }
  }

  #consume(chunk) {
    if (!(chunk instanceof Uint8Array) || chunk.byteLength > chunkLimit || chunk.byteLength === 0) throw new Error('invalid chunk size');
    let position = 0;
    while (position < chunk.length) {
      if (this.#frame === null) {
        const count = Math.min(4 - this.#headerLength, chunk.length - position);
        this.#header.set(chunk.subarray(position, position + count), this.#headerLength);
        position += count;
        this.#headerLength += count;
        if (this.#headerLength < 4) return;
        const size = new DataView(this.#header.buffer).getUint32(0);
        if (size === 0 || size > frameLimit) throw new Error('invalid frame length');
        this.#frame = new Uint8Array(size);
        this.#offset = 0;
        this.#headerLength = 0;
      }
      const count = Math.min(this.#frame.length - this.#offset, chunk.length - position);
      this.#frame.set(chunk.subarray(position, position + count), this.#offset);
      this.#offset += count;
      position += count;
      if (this.#offset === this.#frame.length) {
        const frame = this.#frame;
        this.#frame = null;
        this.onFrame(frame);
      }
    }
  }
}
