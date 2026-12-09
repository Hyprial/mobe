/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.9, §2.5, C §2.5):
 * - `avatar.image.read` returns at most 65536 bytes per call; the reader asks again from the returned offset until
 *   `totalBytes` arrive, checks the whole image against the returned sha256 and only then makes a `blob:` URL.
 *   A digest mismatch or a read that stops advancing is a failure; the caller falls back to the mobé.
 * - Upload follows C1 in three steps: begin → append in `chunkBytes` pieces → commit. An `UPLOAD_OFFSET_MISMATCH`
 *   carries `received` and the upload continues from there. A begin whose outcome is unknown is sent again with
 *   the same idempotency key, so the daemon replays the first upload instead of opening a second one.
 *   Append and commit outcomes that stay unknown surface as unknown; nothing is retried blindly.
 * - The GUI uploads the original file, never resized (P2 decision), and offers only JPG and PNG up to 5 MB.
 * - 2026-12-09: read bytes must pass the same rule as an upload (`acceptsAvatarImage`), with the type taken from
 *   the PNG / JPEG signature rather than the declared contentType; the blob is labelled with that type. Anything
 *   else, or a `totalBytes` over 5 MB on any slice, is a read failure: no `blob:` URL is made and the loader keeps
 *   the default look. The contract mock's sensitive-data gate makes every contentBase64 example decode to the
 *   sentinel `example-not-a-credential`, so the preview's example image takes this path; that gate stays.
 */
import { DomainError, TransportError } from '../../../../client';
import type {
  AvatarImageReadParams,
  AvatarImageReadResult,
  AvatarImageUploadAppendParams,
  AvatarImageUploadAppendResult,
  AvatarImageUploadBeginParams,
  AvatarImageUploadBeginResult,
  AvatarImageUploadCommitParams,
  AvatarImageUploadCommitResult,
} from '../../../../client/generated/types';

export const AVATAR_IMAGE_TYPES = ['image/jpeg', 'image/png'] as const;
export const AVATAR_IMAGE_MAX_BYTES = 5 * 1024 * 1024;
export const AVATAR_IMAGE_RULE = '图片需为 JPG / PNG，5 MB 以内';

const READ_LENGTH = 65536;
const BEGIN_ATTEMPTS = 3;

export type ImageReader = (params: AvatarImageReadParams) => Promise<AvatarImageReadResult>;

export interface ImageUploader {
  readonly begin: (params: AvatarImageUploadBeginParams) => Promise<AvatarImageUploadBeginResult>;
  readonly append: (params: AvatarImageUploadAppendParams) => Promise<AvatarImageUploadAppendResult>;
  readonly commit: (params: AvatarImageUploadCommitParams) => Promise<AvatarImageUploadCommitResult>;
}

/** Raised before any request when a file is not an accepted avatar image. */
export class AvatarImageRejected extends Error {
  constructor() {
    super(AVATAR_IMAGE_RULE);
    this.name = 'AvatarImageRejected';
  }
}

/** True when the file is a JPG or PNG no larger than 5 MB. */
export function acceptsAvatarImage(file: Pick<File, 'type' | 'size'>): boolean {
  return (AVATAR_IMAGE_TYPES as readonly string[]).includes(file.type) && file.size <= AVATAR_IMAGE_MAX_BYTES;
}

const SIGNATURES: readonly (readonly [string, readonly number[]])[] = [
  ['image/png', [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]],
  ['image/jpeg', [0xff, 0xd8, 0xff]],
];

function imageTypeOf(bytes: Uint8Array): string | null {
  const match = SIGNATURES.find(([, signature]) => signature.every((value, index) => bytes[index] === value));
  return match ? match[0] : null;
}

function notAnAvatarImage(): Error {
  return new Error('avatar image is not a JPG or PNG up to 5 MB');
}

function toBase64(bytes: Uint8Array): string {
  let binary = '';
  for (let index = 0; index < bytes.length; index += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(index, index + 0x8000));
  }
  return btoa(binary);
}

function fromBase64(text: string): Uint8Array {
  const binary = atob(text);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}

/** Lower-case hex SHA-256 of the bytes, as the daemon reports it. */
export async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes as BufferSource));
  return Array.from(digest, (value) => value.toString(16).padStart(2, '0')).join('');
}

/** Reads the whole image in daemon-sized pieces and returns its bytes after the digest check. */
export async function readImageBytes(
  read: ImageReader,
  imageId: string,
): Promise<{ readonly bytes: Uint8Array; readonly contentType: string }> {
  const parts: Uint8Array[] = [];
  let offset = 0;
  let total = Number.POSITIVE_INFINITY;
  let digest = '';
  while (offset < total) {
    const piece = await read({ imageId, offset, length: READ_LENGTH });
    if (piece.totalBytes > AVATAR_IMAGE_MAX_BYTES) throw notAnAvatarImage();
    const data = fromBase64(piece.dataBase64);
    if (piece.offset !== offset || (data.length === 0 && offset < piece.totalBytes)) {
      throw new Error(`avatar.image.read stopped at offset ${offset}`);
    }
    parts.push(data);
    offset += data.length;
    total = piece.totalBytes;
    digest = piece.sha256;
  }
  const bytes = new Uint8Array(offset);
  let at = 0;
  for (const part of parts) {
    bytes.set(part, at);
    at += part.length;
  }
  if ((await sha256Hex(bytes)) !== digest) throw new Error('avatar image digest mismatch');
  const contentType = imageTypeOf(bytes);
  if (!contentType || !acceptsAvatarImage({ type: contentType, size: bytes.length })) throw notAnAvatarImage();
  return { bytes, contentType };
}

/** Reads the image and returns a `blob:` URL the caller owns and must revoke. */
export async function readImageUrl(read: ImageReader, imageId: string): Promise<string> {
  const { bytes, contentType } = await readImageBytes(read, imageId);
  return URL.createObjectURL(new Blob([bytes as BlobPart], { type: contentType }));
}

function newIdempotencyKey(): string {
  const random = new Uint8Array(18);
  crypto.getRandomValues(random);
  return `av-${toBase64(random).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')}`;
}

function outcomeUnknown(error: unknown): boolean {
  return error instanceof TransportError && error.kind !== 'aborted' && error.dispatch !== 'not-dispatched';
}

function receivedOf(error: unknown): number | null {
  if (!(error instanceof DomainError) || error.code !== 'UPLOAD_OFFSET_MISMATCH') return null;
  const received = (error.data as { readonly received?: unknown } | null)?.received;
  return typeof received === 'number' && Number.isInteger(received) && received >= 0 ? received : null;
}

function throwIfAborted(signal: AbortSignal | undefined): void {
  if (signal?.aborted) throw new DOMException('avatar upload cancelled', 'AbortError');
}

async function beginOnce(
  uploader: ImageUploader,
  params: AvatarImageUploadBeginParams,
  signal: AbortSignal | undefined,
): Promise<AvatarImageUploadBeginResult> {
  for (let attempt = 1; ; attempt += 1) {
    throwIfAborted(signal);
    try {
      return await uploader.begin(params);
    } catch (error) {
      if (!outcomeUnknown(error) || attempt >= BEGIN_ATTEMPTS) throw error;
    }
  }
}

/** Uploads one avatar image and returns the committed image id. */
export async function uploadImage(
  uploader: ImageUploader,
  file: File,
  signal?: AbortSignal,
  onProgress?: (sent: number, total: number) => void,
): Promise<{ readonly imageId: string }> {
  if (!acceptsAvatarImage(file)) throw new AvatarImageRejected();
  const bytes = new Uint8Array(await file.arrayBuffer());
  const begun = await beginOnce(uploader, {
    contentType: file.type as AvatarImageUploadBeginParams['contentType'],
    bytes: bytes.length,
    sha256: await sha256Hex(bytes),
    idempotencyKey: newIdempotencyKey(),
  }, signal);
  let offset = 0;
  onProgress?.(offset, bytes.length);
  while (offset < bytes.length) {
    throwIfAborted(signal);
    const chunk = bytes.subarray(offset, offset + begun.chunkBytes);
    try {
      const { received } = await uploader.append({ uploadId: begun.uploadId, offset, dataBase64: toBase64(chunk) });
      if (received <= offset) throw new Error(`avatar.image.upload.append did not advance past ${offset}`);
      offset = received;
    } catch (error) {
      const received = receivedOf(error);
      if (received === null || received === offset) throw error;
      offset = received;
    }
    onProgress?.(Math.min(offset, bytes.length), bytes.length);
  }
  throwIfAborted(signal);
  return uploader.commit({ uploadId: begun.uploadId });
}
