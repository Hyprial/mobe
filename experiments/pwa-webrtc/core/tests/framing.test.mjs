// Byte framing tests for experiments/pwa-webrtc/core/browser/protocol.mjs.
//
// Public API under test: encodeFrame(Uint8Array) and FrameDecoder(onFrame)
// with push(Uint8Array). This is the continuous byte stream carried by the
// rpc/events reliable ordered data channels, so frames and chunks are not
// aligned: a header may be split across pushes, several frames may share one
// push, and an 8 MiB body always arrives in many <=16 KiB slices.
//
// Frozen contract (TDD brief plus pwa-webrtc-host-brief.md, 2026-12-30):
//   frame        = u32 big-endian payload length + payload;
//   payload      = one type byte (0 = UTF-8 JSON, 1 = synthetic binary echo)
//                  followed by up to 8 MiB of body, so legal lengths are
//                  1..=8 MiB+1 = 1..=8388609 and the maximum frame is 8388613
//                  bytes, which is 513 slices of at most 16 KiB;
//   chunk        = one push, 1..=16384 bytes;
//   length 0 and any length above the cap are refused as soon as the header
//                  is complete, without waiting for body bytes, and no frame
//                  is delivered from the stream afterwards (the stream
//                  position is no longer knowable, mirroring
//                  crates/mobe-client-core/src/wire/frame.rs, which rejects
//                  len == 0 and len > MAX immediately and closes the stream).
// The chunk-limit cases use a well formed frame rather than zero bytes: a
// zero-filled oversized chunk would also be refused for its illegal zero
// length header, which would prove nothing about the chunk limit. The same
// frame split into legal slices is the positive control.
// The framing layer does not interpret the type byte: tests assert it is
// delivered unchanged as payload byte 0.
//
// Oracles are independent of the module: expected headers are written with
// DataView and some frames are built by hand instead of with encodeFrame, and
// large payloads are compared by SHA-256 plus length rather than by the
// encoder's own output. Two decoders are fed interleaved to prove that no
// state is shared between the rpc and events directions.
//
// Not covered here (outside this public API): sender-side slicing into <=16
// KiB writes, bufferedAmount high/low watermarks, per-channel backpressure,
// timeouts, and the JSON/binary meaning of the type byte. Those live in the
// client/host transport and in the main agent's integration tests.

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { FrameDecoder, encodeFrame } from '../browser/protocol.mjs';
import {
  FRAME_TYPE_BINARY,
  FRAME_TYPE_JSON,
  MAX_BODY_BYTES,
  MAX_CHUNK_BYTES,
  MAX_FRAME_PAYLOAD,
  assertBytesEqual,
  chunksOf,
  collector,
  drain,
  feed,
  headerForLength,
  ignoreFailure,
  manualFrame,
  mustReject,
  patternedBytes,
  payloadFor,
  sha256OfBytes,
  utf8,
} from './helpers.mjs';

function decoded() {
  const { frames, onFrame } = collector();
  return { frames, decoder: new FrameDecoder(onFrame) };
}

describe('encodeFrame', () => {
  it('writes a u32 big-endian length prefix and keeps the payload bytes', async (t) => {
    const lengths = [1, 2, 255, 256, 4096, 16380, 65535, 65536, 1048576];
    for (const length of lengths) {
      await t.test(`length ${length}`, async () => {
        const payload = patternedBytes(length, length % 7);
        const frame = await encodeFrame(payload);
        assert.ok(frame instanceof Uint8Array);
        assert.equal(frame.byteLength, length + 4);
        const expectedHeader = headerForLength(length);
        assertBytesEqual(frame.subarray(0, 4), expectedHeader, 'header');
        assertBytesEqual(frame.subarray(4), payload, 'payload');
      });
    }
  });

  it('accepts the maximum payload of one type byte plus 8 MiB', async () => {
    const payload = payloadFor(FRAME_TYPE_BINARY, patternedBytes(MAX_BODY_BYTES, 1));
    assert.equal(payload.byteLength, MAX_FRAME_PAYLOAD);
    const frame = await encodeFrame(payload);
    assert.equal(frame.byteLength, MAX_FRAME_PAYLOAD + 4);
    assertBytesEqual(frame.subarray(0, 4), headerForLength(MAX_FRAME_PAYLOAD), 'max header');
    assert.equal(frame[4], FRAME_TYPE_BINARY);
  });

  it('rejects empty and over-long payloads', async (t) => {
    const cases = {
      'zero bytes': new Uint8Array(0),
      '8 MiB body plus two type bytes': new Uint8Array(MAX_FRAME_PAYLOAD + 1),
    };
    for (const [name, payload] of Object.entries(cases)) {
      await t.test(name, async () => {
        await mustReject(() => encodeFrame(payload), name);
      });
    }
  });

  it('rejects input that is not a Uint8Array', async (t) => {
    const cases = {
      string: 'abc',
      array: [1, 2, 3],
      arrayBuffer: new ArrayBuffer(4),
      null: null,
      undefined: undefined,
      number: 12,
    };
    for (const [name, value] of Object.entries(cases)) {
      await t.test(name, async () => {
        await mustReject(() => encodeFrame(value), name);
      });
    }
  });
});

describe('FrameDecoder reassembly', () => {
  it('round-trips frames of many sizes through 16 KiB chunks', async (t) => {
    const lengths = [1, 2, 15, 255, 256, 4096, 16379, 16380, 16381, 16384, 16385, 65535, 65536, 1048576];
    for (const length of lengths) {
      await t.test(`payload ${length}`, async () => {
        const payload = patternedBytes(length, length % 5);
        const wire = manualFrame(payload);
        const { frames, decoder } = decoded();
        await feed(decoder, chunksOf(wire, MAX_CHUNK_BYTES));
        assert.equal(frames.length, 1);
        assertBytesEqual(frames[0], payload, 'reassembled payload');
      });
    }
  });

  it('decodes a frame that fits exactly into one 16 KiB slice and one byte more', async () => {
    const exact = patternedBytes(MAX_CHUNK_BYTES - 4, 2);
    const first = decoded();
    await feed(first.decoder, [manualFrame(exact)]);
    assert.equal(first.frames.length, 1);
    assertBytesEqual(first.frames[0], exact, 'single slice frame');
    const second = decoded();
    const larger = patternedBytes(MAX_CHUNK_BYTES - 3, 2);
    await feed(second.decoder, chunksOf(manualFrame(larger), MAX_CHUNK_BYTES));
    assert.equal(second.frames.length, 1);
    assertBytesEqual(second.frames[0], larger, 'two slice frame');
  });

  it('reassembles a stream fed one byte at a time', async () => {
    const payloads = [patternedBytes(1, 1), patternedBytes(7, 2), patternedBytes(300, 3), patternedBytes(2, 4)];
    const wire = Uint8Array.from(payloads.flatMap((payload) => [...manualFrame(payload)]));
    const { frames, decoder } = decoded();
    await feed(decoder, chunksOf(wire, 1));
    assert.equal(frames.length, payloads.length);
    payloads.forEach((payload, index) => assertBytesEqual(frames[index], payload, `frame ${index}`));
  });

  it('emits several frames from one push in order and keeps a trailing partial frame', async () => {
    const first = patternedBytes(10, 1);
    const second = patternedBytes(20, 2);
    const third = patternedBytes(30, 3);
    const wire = new Uint8Array(manualFrame(first).length + manualFrame(second).length + manualFrame(third).length);
    wire.set(manualFrame(first), 0);
    wire.set(manualFrame(second), manualFrame(first).length);
    wire.set(manualFrame(third), manualFrame(first).length + manualFrame(second).length);
    const { frames, decoder } = decoded();
    await feed(decoder, [wire.subarray(0, wire.length - 7)]);
    assert.equal(frames.length, 2);
    assertBytesEqual(frames[0], first, 'first');
    assertBytesEqual(frames[1], second, 'second');
    await feed(decoder, [wire.subarray(wire.length - 7)]);
    assert.equal(frames.length, 3);
    assertBytesEqual(frames[2], third, 'third');
  });

  it('accepts frames built by an independent producer', async () => {
    const body = utf8('{"id":1,"op":"health"}');
    const payload = payloadFor(FRAME_TYPE_JSON, body);
    const wire = manualFrame(payload);
    const { frames, decoder } = decoded();
    await feed(decoder, chunksOf(wire, 3));
    assert.equal(frames.length, 1);
    assert.equal(frames[0][0], FRAME_TYPE_JSON);
    assert.equal(new TextDecoder().decode(frames[0].subarray(1)), '{"id":1,"op":"health"}');
  });

  it('does not emit a frame before its body is complete', async () => {
    const payload = patternedBytes(100, 5);
    const wire = manualFrame(payload);
    const { frames, decoder } = decoded();
    await feed(decoder, [wire.subarray(0, 4), wire.subarray(4, 60)]);
    assert.equal(frames.length, 0);
    await feed(decoder, [wire.subarray(60)]);
    assert.equal(frames.length, 1);
    assertBytesEqual(frames[0], payload, 'completed payload');
  });

  it('reassembles the maximum frame of one type byte plus 8 MiB across 513 slices', async () => {
    const body = patternedBytes(MAX_BODY_BYTES, 9);
    const payload = payloadFor(FRAME_TYPE_BINARY, body);
    const wire = await encodeFrame(payload);
    const chunks = [...chunksOf(wire, MAX_CHUNK_BYTES)];
    assert.equal(chunks.length, 513);
    assert.ok(chunks.every((chunk) => chunk.byteLength <= MAX_CHUNK_BYTES));
    const { frames, decoder } = decoded();
    await feed(decoder, chunks.slice(0, 512));
    assert.equal(frames.length, 0, 'no frame before the final slice');
    await feed(decoder, chunks.slice(512));
    assert.equal(frames.length, 1);
    assert.equal(frames[0].byteLength, MAX_FRAME_PAYLOAD);
    assert.equal(frames[0][0], FRAME_TYPE_BINARY);
    assert.equal(sha256OfBytes(frames[0].subarray(1)), sha256OfBytes(body));
  });

  it('keeps two directions independent when 8 MiB frames are interleaved', async () => {
    const upBody = patternedBytes(MAX_BODY_BYTES, 11);
    const downBody = patternedBytes(MAX_BODY_BYTES, 12);
    const up = decoded();
    const down = decoded();
    const upChunks = [...chunksOf(await encodeFrame(payloadFor(FRAME_TYPE_BINARY, upBody)), MAX_CHUNK_BYTES)];
    const downChunks = [...chunksOf(manualFrame(payloadFor(FRAME_TYPE_JSON, downBody)), MAX_CHUNK_BYTES)];
    for (let index = 0; index < upChunks.length; index += 1) {
      await up.decoder.push(upChunks[index]);
      await down.decoder.push(downChunks[index]);
    }
    await drain();
    assert.equal(up.frames.length, 1);
    assert.equal(down.frames.length, 1);
    assert.equal(up.frames[0][0], FRAME_TYPE_BINARY);
    assert.equal(down.frames[0][0], FRAME_TYPE_JSON);
    assert.equal(sha256OfBytes(up.frames[0].subarray(1)), sha256OfBytes(upBody));
    assert.equal(sha256OfBytes(down.frames[0].subarray(1)), sha256OfBytes(downBody));
  });
});

describe('FrameDecoder limits and failure states', () => {
  it('rejects an over-long length as soon as the header arrives, without body bytes', async () => {
    const { frames, decoder } = decoded();
    const valid = patternedBytes(8, 1);
    await feed(decoder, [manualFrame(valid)]);
    assert.equal(frames.length, 1, 'control frame decodes');
    await mustReject(() => decoder.push(headerForLength(MAX_FRAME_PAYLOAD + 1)), 'over-long header');
    await mustReject(() => decoder.push(headerForLength(0xffffffff)), 'u32 maximum header');
    assert.equal(frames.length, 1);
  });

  it('rejects an over-long header split across pushes', async () => {
    const { decoder } = decoded();
    const header = headerForLength(MAX_FRAME_PAYLOAD + 1);
    await decoder.push(header.subarray(0, 2));
    await mustReject(() => decoder.push(header.subarray(2)), 'second half of the header');
  });

  it('rejects a zero length frame as an illegal length', async () => {
    const { frames, decoder } = decoded();
    await mustReject(() => decoder.push(headerForLength(0)), 'zero length header');
    assert.equal(frames.length, 0);
  });

  it('delivers no frame from stream bytes after a fatal framing error', async () => {
    const { frames, decoder } = decoded();
    await mustReject(() => decoder.push(headerForLength(MAX_FRAME_PAYLOAD + 1)), 'over-long header');
    const later = manualFrame(payloadFor(FRAME_TYPE_JSON, utf8('{"id":2,"op":"health"}')));
    await ignoreFailure(() => decoder.push(later));
    await drain();
    assert.equal(frames.length, 0);
  });

  it('accepts a 16 KiB chunk and refuses larger or empty chunks', async (t) => {
    await t.test('exactly 16 KiB is accepted', async () => {
      const { frames, decoder } = decoded();
      const payload = patternedBytes(MAX_CHUNK_BYTES - 4, 6);
      await feed(decoder, [manualFrame(payload)]);
      assert.equal(frames.length, 1);
    });
    await t.test('16 KiB plus one byte is refused even for a well formed frame', async () => {
      const { frames, decoder } = decoded();
      const payload = patternedBytes(MAX_CHUNK_BYTES + 1 - 4, 6);
      const wire = manualFrame(payload);
      assert.equal(wire.byteLength, MAX_CHUNK_BYTES + 1);
      await mustReject(() => decoder.push(wire), 'oversized chunk carrying a valid frame');
      assert.equal(frames.length, 0);
    });
    await t.test('the same frame is accepted when split into legal chunks', async () => {
      const { frames, decoder } = decoded();
      const payload = patternedBytes(MAX_CHUNK_BYTES + 1 - 4, 6);
      const wire = manualFrame(payload);
      await feed(decoder, [wire.subarray(0, MAX_CHUNK_BYTES), wire.subarray(MAX_CHUNK_BYTES)]);
      assert.equal(frames.length, 1);
      assertBytesEqual(frames[0], payload, 'control payload');
    });
    await t.test('an empty chunk is refused', async () => {
      const { frames, decoder } = decoded();
      await mustReject(() => decoder.push(new Uint8Array(0)), 'empty chunk');
      assert.equal(frames.length, 0);
    });
  });

  it('refuses pushes that are not bytes', async (t) => {
    const cases = { string: 'text frame', array: [0, 0, 0, 1], arrayBuffer: new ArrayBuffer(8), null: null };
    for (const [name, value] of Object.entries(cases)) {
      await t.test(name, async () => {
        const { frames, decoder } = decoded();
        await mustReject(() => decoder.push(value), name);
        assert.equal(frames.length, 0);
      });
    }
  });

  it('keeps delivering independent frame buffers on a healthy stream', async () => {
    const { frames, decoder } = decoded();
    const first = patternedBytes(64, 7);
    const second = patternedBytes(64, 8);
    await feed(decoder, chunksOf(manualFrame(first), 5));
    await feed(decoder, chunksOf(manualFrame(second), 5));
    assert.equal(frames.length, 2);
    assert.notEqual(frames[0].buffer, frames[1].buffer);
    assertBytesEqual(frames[0], first, 'first payload');
    assertBytesEqual(frames[1], second, 'second payload');
  });
});
