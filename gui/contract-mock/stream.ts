/**
 * SSE stream helpers for Contract Mock: Accept negotiation, frame encoding,
 * opening-frame resolution and terminal-frame detection.
 *
 * Decision record (#1286, 2026-12-18)
 * - Stream framing is driven exclusively by method metadata (`entry.stream`)
 *   and published contract examples, with zero hardcoded method names.
 * - Stream methods require an explicit `Accept: text/event-stream` media type
 *   (q > 0); wildcards do not start a stream so unary and stream surfaces are
 *   never interchangeable. Unary methods accept omitted `Accept`, wildcards,
 *   or `application/json`, and refuse `text/event-stream`-only requests with
 *   406 `HTTP_NOT_ACCEPTABLE`.
 * - Every SSE frame carries `event: <type>\ndata: <single-line JSON>\n\n` in
 *   UTF-8 within the 4096-byte bound. Heartbeats use `: ping\n\n` at 15s by
 *   default. Streams close cleanly after `catalog` or `reset(expiry)` frames
 *   and otherwise stay open for heartbeats until cancelled.
 */

import type { ExampleCase, MethodEntry } from './contract.ts';

export const SSE_MEDIA_TYPE = 'text/event-stream';
export const SSE_CONTENT_TYPE = 'text/event-stream; charset=utf-8';
export const SSE_HEARTBEAT_COMMENT = ': ping\n\n';
export const DEFAULT_STREAM_HEARTBEAT_MS = 15_000;
export const DEFAULT_STREAM_WRITE_TIMEOUT_MS = 5_000;
export const MAX_PENDING_STREAM_FRAMES = 8;
export const MAX_SSE_FRAME_BYTES = 4096;

export interface MockStreamFrame {
  event: string;
  data: Record<string, unknown>;
  encoded: string;
}

const STREAM_SUCCESS_KINDS: readonly string[] = ['success', 'empty', 'unconfigured'];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function parseAccept(raw: string | null | undefined): Array<{ media: string; q: number }> {
  if (raw === null || raw === undefined || raw.trim() === '') return [];
  const entries: Array<{ media: string; q: number }> = [];
  for (const part of raw.split(',')) {
    const segments = part
      .split(';')
      .map((item) => item.trim())
      .filter(Boolean);
    if (segments.length === 0) continue;
    const media = segments[0].toLowerCase();
    let q = 1;
    for (const parameter of segments.slice(1)) {
      const match = /^q\s*=\s*(\d+(?:\.\d+)?)$/i.exec(parameter);
      if (match !== null) {
        q = Number(match[1]);
        break;
      }
    }
    if (Number.isFinite(q) && q > 0) entries.push({ media, q });
  }
  return entries;
}

export function acceptsEventStream(raw: string | null | undefined): boolean {
  return parseAccept(raw).some((entry) => entry.media === SSE_MEDIA_TYPE);
}

export function acceptsJson(raw: string | null | undefined): boolean {
  if (raw === null || raw === undefined || raw.trim() === '') return true;
  return parseAccept(raw).some(
    (entry) => entry.media === 'application/json' || entry.media === 'application/*' || entry.media === '*/*',
  );
}

export function isOpeningFrame(result: unknown): boolean {
  if (!isRecord(result)) return false;
  if (result.type === 'reset' && result.reason === 'open') return true;
  return result.seq === 1 && result.type !== 'catalog';
}

export function openingExample(entry: MethodEntry): ExampleCase | undefined {
  return (
    entry.examples.find(
      (example) =>
        STREAM_SUCCESS_KINDS.includes(example.kind) &&
        isRecord(example.result) &&
        example.result.type === 'reset' &&
        example.result.reason === 'open',
    ) ??
    entry.examples.find(
      (example) =>
        STREAM_SUCCESS_KINDS.includes(example.kind) &&
        isRecord(example.result) &&
        example.result.seq === 1,
    )
  );
}

export function closesAfterFrame(data: Record<string, unknown>): boolean {
  return data.type === 'catalog' || (data.type === 'reset' && data.reason === 'expiry');
}

export function encodeSseFrame(payload: Record<string, unknown>): MockStreamFrame | null {
  const type = payload.type;
  if (typeof type !== 'string' || type.length === 0 || /[\r\n]/.test(type)) return null;
  let json: string;
  try {
    json = JSON.stringify(payload);
  } catch {
    return null;
  }
  if (typeof json !== 'string' || /[\r\n]/.test(json)) return null;
  const encoded = `event: ${type}\ndata: ${json}\n\n`;
  if (new TextEncoder().encode(encoded).length > MAX_SSE_FRAME_BYTES) return null;
  return { event: type, data: payload, encoded };
}
