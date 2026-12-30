import { chunkLimit, digest, encodeFrame, fingerprint, FrameDecoder, nonce, signEnvelope, verifyEnvelope } from './protocol.mjs';

const highWater = 256 * 1024;
const lowWater = 64 * 1024;
const bytesLimit = 8 * 1024 * 1024;
const encoder = new TextEncoder();
const decoder = new TextDecoder('utf-8', { fatal: true });
const signalLimit = 64 * 1024;

function waitFor(target, eventNames, ready, signal, label) {
  return new Promise((resolve, reject) => {
    const abort = () => finish(new Error(`${label} deadline`));
    const check = () => {
      try {
        const value = ready();
        if (value) finish(null, value);
      } catch (error) {
        finish(error);
      }
    };
    function finish(error, value) {
      for (const type of eventNames) target.removeEventListener(type, check);
      signal.removeEventListener('abort', abort);
      if (error) reject(error);
      else resolve(value);
    }
    for (const type of eventNames) target.addEventListener(type, check);
    signal.addEventListener('abort', abort, { once: true });
    if (signal.aborted) abort();
    else check();
  });
}

function exchange(socket, packet, signal) {
  return new Promise((resolve, reject) => {
    const abort = () => finish(new Error('signaling deadline'));
    const closed = () => finish(new Error('signaling closed'));
    const message = event => {
      try {
        if (typeof event.data !== 'string' || event.data.length > signalLimit) throw new Error('invalid signaling packet');
        const reply = JSON.parse(event.data);
        if (reply.kind === 'error') throw new Error('Host rejected negotiation');
        finish(null, reply);
      } catch (error) {
        finish(error);
      }
    };
    function finish(error, value) {
      socket.removeEventListener('message', message);
      socket.removeEventListener('close', closed);
      signal.removeEventListener('abort', abort);
      if (error) reject(error);
      else resolve(value);
    }
    socket.addEventListener('message', message);
    socket.addEventListener('close', closed);
    signal.addEventListener('abort', abort, { once: true });
    if (signal.aborted) abort();
    else if (socket.readyState !== WebSocket.OPEN) closed();
    else socket.send(JSON.stringify(packet));
  });
}

function jsonPayload(data) {
  const json = encoder.encode(JSON.stringify(data));
  const payload = new Uint8Array(json.length + 1);
  payload.set(json, 1);
  return payload;
}

function socketState(socket) {
  if (socket.readyState >= WebSocket.CLOSING) throw new Error('signaling connection failed');
  return socket.readyState === WebSocket.OPEN;
}

function channelState(pc, channels) {
  if (['failed', 'closed'].includes(pc.connectionState) || pc.iceConnectionState === 'failed') throw new Error('ICE/DTLS connection failed');
  if (channels.some(channel => ['closing', 'closed'].includes(channel.readyState))) throw new Error('DataChannel closed');
  return channels.every(channel => channel.readyState === 'open');
}

function candidate(info) {
  if (!info) return null;
  return {
    type: info.candidateType,
    protocol: info.protocol ?? null,
    relayProtocol: info.relayProtocol ?? null,
  };
}

async function gather(pc, signal) {
  await waitFor(pc, ['icegatheringstatechange'], () => pc.iceGatheringState === 'complete', signal, 'ICE gathering');
  return pc.localDescription.sdp;
}

export class RtcSession {
  constructor({ identity, rtc, privateKey, publicKey, signalUrl, register, epoch = 0, cursor = 0 }) {
    if (!isSecureContext) throw new Error('HTTPS required');
    this.identity = identity;
    this.signalUrl = signalUrl;
    this.register = register;
    this.rtc = rtc;
    this.privateKey = privateKey;
    this.publicKey = publicKey;
    this.epoch = epoch;
    this.cursor = cursor;
    this.events = [];
    this.eventProgress = new EventTarget();
    this.pending = new Map();
    this.nextId = 0;
    this.sendGeneration = 0;
    this.queue = Promise.resolve();
    this.queuedBytes = 0;
    this.peakBuffered = 0;
    this.state = 'idle';
    this.authorized = false;
  }

  async connect({ timeout = 15_000 } = {}) {
    await this.#single(() => this.#negotiate('new', timeout));
    return this.diagnostics();
  }

  async recover({ forceRestart = false } = {}) {
    return this.#single(async () => {
      this.recovery = null;
      if (this.authorized && !forceRestart) {
        try {
          await this.rpc('health', {}, 1000);
          return 'healthy';
        } catch {
          this.#pause();
        }
      }
      if (this.pc && this.channels?.every(channel => channel.readyState === 'open')) {
        try {
          await this.#negotiate('restart', 5_000);
          this.recovery = 'restart succeeded';
          return 'restart';
        } catch (error) {
          this.recovery = error.message;
        }
      }
      await this.#negotiate('new', 15_000);
      return 'new';
    });
  }

  #single(operation) {
    if (this.transition) return this.transition;
    this.transition = operation().finally(() => { this.transition = null; });
    return this.transition;
  }

  #pause() {
    this.authorized = false;
    this.sendGeneration++;
    for (const pending of this.pending.values()) pending.reject(new Error('connection retired'));
    this.pending.clear();
    this.binary?.reject(new Error('connection retired'));
    this.binary = null;
  }

  freeze() {
    this.#pause();
    this.negotiation?.abort();
    this.state = 'suspended';
  }

  closeTransport() {
    this.#pause();
    this.pc?.close();
    this.pc = null;
    this.channels = null;
  }

  async #negotiate(mode, timeout) {
    this.#pause();
    if (mode === 'new') {
      this.closeTransport();
      const peer = new RTCPeerConnection(this.rtc);
      this.pc = peer;
      this.channels = ['rpc', 'events'].map(label => this.#attach(peer, label));
      peer.addEventListener('connectionstatechange', () => {
        if (peer !== this.pc || !this.authorized || !['failed', 'closed'].includes(peer.connectionState)) return;
        this.#pause();
        this.state = 'disconnected';
        this.onConnectionLoss?.();
      });
    }
    const pc = this.pc;
    const channels = this.channels;
    this.state = 'signaling';
    this.lastFailure = null;
    const negotiation = new AbortController();
    this.negotiation = negotiation;
    const signal = AbortSignal.any([negotiation.signal, AbortSignal.timeout(timeout)]);
    const { target, browserKey, hostKey } = this.identity;
    const base = { kind: 'hello', mode, session: nonce(), epoch: ++this.epoch, target, browserKey, hostKey, browserNonce: nonce(), hostNonce: '', expires: Date.now() + 40_000, prior: '', sdp: '' };
    const socket = new WebSocket(this.signalUrl);
    try {
      await waitFor(socket, ['open', 'error', 'close'], () => socketState(socket), signal, 'signaling connection');
      await this.register?.(packet => exchange(socket, packet, signal));
      const hello = await signEnvelope(this.privateKey, base);
      const challenge = await exchange(socket, hello, signal);
      const { hostNonce: _nonce, ...helloFields } = base;
      await verifyEnvelope(this.publicKey, challenge, { ...helloFields, kind: 'challenge', prior: await digest(hello.signature) });
      if (!/^[\da-f]{32}$/.test(challenge.hostNonce)) throw new Error('invalid Host challenge');
      this.state = 'gathering';
      if (mode === 'restart') pc.restartIce();
      await pc.setLocalDescription(await pc.createOffer());
      const sdp = await gather(pc, signal);
      const offer = await signEnvelope(this.privateKey, { ...base, kind: 'offer', hostNonce: challenge.hostNonce, prior: await digest(challenge.signature), sdp });
      this.state = 'answer';
      const answer = await exchange(socket, offer, signal);
      const { sdp: _sdp, ...answerFields } = helloFields;
      await verifyEnvelope(this.publicKey, answer, { ...answerFields, kind: 'answer', hostNonce: challenge.hostNonce, prior: await digest(offer.signature) });
      fingerprint(answer.sdp);
      this.state = 'channels';
      await pc.setRemoteDescription({ type: 'answer', sdp: answer.sdp });
      await Promise.all(channels.map(channel => waitFor(channel, ['open', 'error', 'close'], () => channelState(pc, [channel]), signal, `${channel.label} channel`)));
      this.state = 'bind';
      const proof = await digest(answer.signature);
      const bound = await this.#request('bind', { proof }, Math.max(200, Math.min(timeout, 5000)), signal);
      if (bound.proof !== proof || bound.epoch !== base.epoch) throw new Error('invalid DataChannel confirmation');
      this.state = 'subscribe';
      const from = this.cursor;
      const { cursor } = await this.#request('subscribe', { cursor: from }, 5000, signal);
      if (!Number.isSafeInteger(cursor) || cursor < from) throw new Error('invalid subscription watermark');
      const catchUp = AbortSignal.any([signal, AbortSignal.timeout(5000)]);
      await waitFor(this.eventProgress, ['event'], () => this.cursor >= cursor, catchUp, 'cursor catch-up');
      this.authorized = true;
      this.state = 'ready';
    } catch (error) {
      this.lastFailure = { stage: this.state, ice: pc.iceConnectionState, connection: pc.connectionState, dtls: pc.sctp?.transport?.state ?? null };
      if (!negotiation.signal.aborted) this.state = `${this.state} failed`;
      if (mode === 'new') this.closeTransport();
      throw error;
    } finally {
      this.negotiation = null;
      socket.close();
    }
  }

  #attach(pc, label) {
    const channel = pc.createDataChannel(label, { ordered: true });
    channel.binaryType = 'arraybuffer';
    channel.bufferedAmountLowThreshold = lowWater;
    const frames = new FrameDecoder(payload => this.#receive(label, payload));
    let deadline;
    channel.addEventListener('message', ({ data }) => {
      if (pc !== this.pc) return;
      try {
        frames.push(new Uint8Array(data));
        if (frames.partial && !deadline) deadline = setTimeout(() => this.closeTransport(), 15_000);
        if (!frames.partial && deadline) { clearTimeout(deadline); deadline = null; }
      } catch {
        this.state = 'invalid channel frame';
        this.closeTransport();
      }
    });
    channel.addEventListener('close', () => {
      clearTimeout(deadline);
      if (this.pc !== pc || (label === 'events' && this.state === 'revoking')) return;
      const wasAuthorized = this.authorized;
      this.#pause();
      if (wasAuthorized) {
        this.state = 'disconnected';
        this.onConnectionLoss?.();
      }
    }, { once: true });
    return channel;
  }

  #receive(label, frame) {
    if (label === 'rpc' && frame[0] === 1) {
      this.binary?.resolve(frame.subarray(1));
      return;
    }
    if (frame[0] !== 0) throw new Error('unexpected frame type');
    const message = JSON.parse(decoder.decode(frame.subarray(1)));
    if (label === 'rpc') {
      const pending = this.pending.get(message.id);
      if (message.ok === true) pending?.resolve(message);
      else pending?.reject(new Error(typeof message.error === 'string' ? message.error : 'RPC denied'));
      return;
    }
    if (!this.authorized && this.state !== 'subscribe') return;
    if (!Number.isSafeInteger(message.epoch) || !Number.isSafeInteger(message.cursor) || message.cursor < 1 || typeof message.value !== 'string') throw new Error('invalid event');
    if (message.epoch !== this.epoch) return;
    if (message.cursor <= this.cursor) return;
    if (message.cursor !== this.cursor + 1) throw new Error('event cursor gap');
    this.cursor = message.cursor;
    if (this.events.length === 128) this.events.shift();
    this.events.push(message);
    this.onEvent?.(message);
    this.eventProgress.dispatchEvent(new Event('event'));
  }

  #enqueue(payload, signal) {
    if (this.queuedBytes + payload.byteLength > bytesLimit + 256 * 1024) return Promise.reject(new Error('send queue full'));
    const pc = this.pc;
    const generation = this.sendGeneration;
    const channel = this.channels?.[0];
    this.queuedBytes += payload.byteLength;
    const operation = this.queue.then(async () => {
      const frame = encodeFrame(payload);
      const maximum = pc?.sctp?.maxMessageSize;
      const size = maximum > 0 ? Math.min(chunkLimit, maximum) : chunkLimit;
      for (let offset = 0; offset < frame.length; offset += size) {
        if (signal.aborted) {
          if (offset && pc === this.pc) this.closeTransport();
          throw new Error('send deadline');
        }
        if (!channel || pc !== this.pc || channel.readyState !== 'open') throw new Error('connection retired');
        if (generation !== this.sendGeneration) {
          if (offset) this.closeTransport();
          throw new Error('connection retired');
        }
        const chunk = frame.subarray(offset, offset + size);
        if (channel.bufferedAmount + chunk.length > highWater) {
          await waitFor(channel, ['bufferedamountlow', 'close', 'error'], () => {
            if (channel.readyState !== 'open') throw new Error('connection retired');
            return channel.bufferedAmount <= lowWater;
          }, signal, 'send backpressure');
          if (pc !== this.pc) throw new Error('connection retired');
          if (generation !== this.sendGeneration) {
            if (offset) this.closeTransport();
            throw new Error('connection retired');
          }
        }
        channel.send(chunk);
        this.peakBuffered = Math.max(this.peakBuffered, channel.bufferedAmount);
      }
    }).catch(error => {
      if (pc === this.pc && generation === this.sendGeneration && !['connection retired', 'send deadline'].includes(error.message)) this.closeTransport();
      throw error;
    }).finally(() => { this.queuedBytes -= payload.byteLength; });
    this.queue = operation.catch(() => {});
    return operation;
  }

  #request(op, params, timeout, outerSignal) {
    const signal = outerSignal ? AbortSignal.any([outerSignal, AbortSignal.timeout(timeout)]) : AbortSignal.timeout(timeout);
    const id = String(++this.nextId);
    if (this.pending.size >= 32) return Promise.reject(new Error('RPC queue full'));
    return new Promise((resolve, reject) => {
      const abort = () => finish(new Error(`${op} deadline`));
      const finish = (error, result) => {
        this.pending.delete(id);
        signal.removeEventListener('abort', abort);
        if (error) reject(error);
        else resolve(result);
      };
      this.pending.set(id, { resolve: result => finish(null, result), reject: finish });
      signal.addEventListener('abort', abort, { once: true });
      if (signal.aborted) abort();
      else this.#enqueue(jsonPayload({ ...params, id, op }), signal).catch(finish);
    });
  }

  rpc(op, params = {}, timeout = 12_000) {
    if (!this.authorized) return Promise.reject(new Error('business not authorized'));
    return this.#request(op, params, timeout);
  }

  retireWithRequest(op, params, timeout) {
    if (!this.authorized) return Promise.reject(new Error('business not authorized'));
    this.authorized = false;
    this.state = 'revoking';
    return this.#request(op, params, timeout).finally(() => this.freeze());
  }

  async requestBinary(payload) {
    if (!this.authorized || this.binary) throw new Error('binary request unavailable');
    if (!(payload instanceof Uint8Array) || payload[0] !== 1 || payload.length > bytesLimit + 1) throw new Error('invalid binary request');
    const signal = AbortSignal.timeout(30_000);
    return new Promise((resolve, reject) => {
      const abort = () => {
        this.closeTransport();
        finish(new Error('echo deadline'));
      };
      const finish = (error, result) => {
        this.binary = null;
        signal.removeEventListener('abort', abort);
        if (error) reject(error);
        else resolve(result);
      };
      this.binary = { resolve: result => finish(null, result), reject: finish };
      signal.addEventListener('abort', abort, { once: true });
      this.#enqueue(payload, signal).catch(finish);
    });
  }

  async diagnostics() {
    const pc = this.pc;
    let path = { kind: 'unselected' };
    if (pc) {
      const stats = await pc.getStats();
      const transport = [...stats.values()].find(report => report.type === 'transport' && report.selectedCandidatePairId);
      const pair = transport ? stats.get(transport.selectedCandidatePairId) : [...stats.values()].find(report => report.type === 'candidate-pair' && report.selected);
      if (pair) {
        const local = candidate(stats.get(pair.localCandidateId));
        const remote = candidate(stats.get(pair.remoteCandidateId));
        if (local?.type && remote?.type) {
          const types = [local.type, remote.type];
          const kind = types.every(type => type === 'relay') ? 'relay-relay' : types.includes('relay') ? 'relay' : types.includes('prflx') ? 'prflx' : 'direct';
          path = { kind, local, remote };
        }
      }
    }
    return {
      authorized: this.authorized,
      channels: this.channels?.map(({ label, ordered, maxRetransmits, maxPacketLifeTime }) => ({ label, ordered, maxRetransmits, maxPacketLifeTime })) ?? [],
      path,
      peakBuffered: this.peakBuffered,
      ufrag: pc?.localDescription?.sdp.match(/^a=ice-ufrag:(.+)$/m)?.[1],
    };
  }
}
