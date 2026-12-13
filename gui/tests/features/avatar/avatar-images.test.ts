/**
 * GUI rework P2 (2026-12-09; P2-plan §1.9, §2.5, C §2.5): avatar image read and upload.
 * Reads go in daemon-sized slices and are checked against the whole-image digest; uploads go begin → append →
 * commit, continue from `received` on an offset mismatch, resend an unknown begin with the same idempotency key,
 * and refuse anything but JPG / PNG up to 5 MB before any request. The last block replays the contract examples
 * through the in-process Contract Mock.
 * 2026-12-09: read bytes must also be a recognisable JPG / PNG up to 5 MB. The contract mock's sensitive-data gate
 * makes every contentBase64 example decode to the sentinel `example-not-a-credential`, so the example image read
 * is refused and no blob URL is made.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';

import { DomainError, TransportError, type RequestDiagnostics } from '../../../src/client';
import { connectContractMock } from '../../../src/dev/contract-mock/index.ts';
import { AVATAR_IMAGE_RULE, AvatarImageRejected, createAvatarPorts } from '../../../src/features/avatar';
import {
  readImageBytes,
  sha256Hex,
  uploadImage,
  type ImageUploader,
} from '../../../src/features/avatar/impl/data/image-bytes';

const DIAGNOSTICS: RequestDiagnostics = {
  method: 'test', requestId: null, status: null, dispatch: 'unknown',
  catalogDigest: null, attempts: 1, startedAt: 0, durationMs: 0,
};

function bytesOf(length: number): Uint8Array {
  return Uint8Array.from({ length }, (_, index) => (index * 7) % 251);
}

const PNG_SIGNATURE = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
const JPEG_SIGNATURE = [0xff, 0xd8, 0xff];
const SENTINEL_BYTES = new Uint8Array(Buffer.from('example-not-a-credential', 'utf8'));

function signed(signature: readonly number[], length: number): Uint8Array {
  const bytes = bytesOf(length);
  bytes.set(signature);
  return bytes;
}

function wholeReader(bytes: Uint8Array, digest: string, contentType: 'image/png' | 'image/jpeg' = 'image/png') {
  return async () => ({ contentType, dataBase64: base64(bytes), offset: 0, sha256: digest, totalBytes: bytes.length });
}

function base64(bytes: Uint8Array): string {
  return Buffer.from(bytes).toString('base64');
}

function pngFile(bytes: Uint8Array, type = 'image/png'): File {
  return new File([bytes as BlobPart], 'a.png', { type });
}

afterEach(() => { vi.restoreAllMocks(); });

describe('readImageBytes', () => {
  it('reads every slice from the returned offset and checks the whole digest', async () => {
    const image = signed(PNG_SIGNATURE, 150_000);
    const digest = await sha256Hex(image);
    const asked: number[] = [];
    const result = await readImageBytes(async ({ offset = 0, length = 65536 }) => {
      asked.push(offset);
      const slice = image.subarray(offset, offset + Math.min(length, 65536));
      return { contentType: 'image/png', dataBase64: base64(slice), offset, sha256: digest, totalBytes: image.length };
    }, 'im.x');
    expect(asked).toEqual([0, 65536, 131072]);
    expect(result.bytes).toEqual(image);
  });

  it('refuses an image whose bytes do not match the digest', async () => {
    const read = async () => ({ contentType: 'image/png' as const, dataBase64: base64(bytesOf(10)), offset: 0, sha256: '0'.repeat(64), totalBytes: 10 });
    await expect(readImageBytes(read, 'im.x')).rejects.toThrow('digest mismatch');
  });

  it('refuses a read that stops advancing', async () => {
    const read = async () => ({ contentType: 'image/png' as const, dataBase64: '', offset: 0, sha256: '0'.repeat(64), totalBytes: 10 });
    await expect(readImageBytes(read, 'im.x')).rejects.toThrow('stopped at offset 0');
  });

  it('refuses bytes that are not a JPG or PNG even when the digest matches', async () => {
    const read = wholeReader(SENTINEL_BYTES, await sha256Hex(SENTINEL_BYTES));
    await expect(readImageBytes(read, 'im.x')).rejects.toThrow('not a JPG or PNG');
  });

  it('refuses an image over 5 MB after the first slice', async () => {
    const asked: number[] = [];
    const head = signed(PNG_SIGNATURE, 65536);
    const read = async ({ offset = 0 }) => {
      asked.push(offset);
      return { contentType: 'image/png' as const, dataBase64: base64(head), offset, sha256: '0'.repeat(64), totalBytes: 5 * 1024 * 1024 + 1 };
    };
    await expect(readImageBytes(read, 'im.x')).rejects.toThrow('not a JPG or PNG');
    expect(asked).toEqual([0]);
  });

  it('accepts JPG bytes and labels them by what they are', async () => {
    const image = signed(JPEG_SIGNATURE, 300);
    const result = await readImageBytes(wholeReader(image, await sha256Hex(image), 'image/png'), 'im.x');
    expect(result).toEqual({ bytes: image, contentType: 'image/jpeg' });
  });
});

function uploader(total: number, overrides: Partial<ImageUploader> = {}) {
  const appended: number[] = [];
  const begins: string[] = [];
  const base: ImageUploader = {
    begin: async (params) => {
      begins.push(params.idempotencyKey);
      return { uploadId: 'up.x', chunkBytes: 65536, expiresAtMs: 1, operationId: params.idempotencyKey, replayed: false };
    },
    append: async ({ offset, dataBase64 }) => {
      appended.push(offset);
      return { received: Math.min(total, offset + Buffer.from(dataBase64, 'base64').length) };
    },
    commit: async () => ({ imageId: 'im.committed' }),
  };
  return { appended, begins, uploader: { ...base, ...overrides } };
}

describe('uploadImage', () => {
  it('sends the file in chunkBytes pieces and reports progress', async () => {
    const image = bytesOf(140_000);
    const { appended, uploader: port } = uploader(image.length);
    const progress: number[] = [];
    const result = await uploadImage(port, pngFile(image), undefined, (sent) => progress.push(sent));
    expect(result).toEqual({ imageId: 'im.committed' });
    expect(appended).toEqual([0, 65536, 131072]);
    expect(progress).toEqual([0, 65536, 131072, 140000]);
  });

  it('continues from received after an offset mismatch', async () => {
    const image = bytesOf(140_000);
    let first = true;
    const { appended, uploader: port } = uploader(image.length);
    const append = port.append;
    const result = await uploadImage({
      ...port,
      append: async (params) => {
        if (first) {
          first = false;
          appended.push(params.offset);
          throw new DomainError('UPLOAD_OFFSET_MISMATCH', 'mismatch', { received: 65536 }, DIAGNOSTICS);
        }
        return append(params);
      },
    }, pngFile(image));
    expect(result.imageId).toBe('im.committed');
    expect(appended).toEqual([0, 65536, 131072]);
  });

  it('resends an unknown begin with the same idempotency key', async () => {
    const image = bytesOf(10);
    let failures = 1;
    const { begins, uploader: port } = uploader(image.length);
    const begin = port.begin;
    await uploadImage({
      ...port,
      begin: async (params) => {
        if (failures-- > 0) {
          begins.push(params.idempotencyKey);
          throw new TransportError('timeout', 'TRANSPORT_TIMEOUT', 'timeout', DIAGNOSTICS);
        }
        return begin(params);
      },
    }, pngFile(image));
    expect(begins).toHaveLength(2);
    expect(begins[0]).toBe(begins[1]);
    expect(begins[0]).toMatch(/^[A-Za-z0-9_-]{22,128}$/);
  });

  it('refuses other types and files over 5 MB before any request', async () => {
    const { begins, uploader: port } = uploader(0);
    await expect(uploadImage(port, pngFile(bytesOf(10), 'image/gif'))).rejects.toBeInstanceOf(AvatarImageRejected);
    const big = { type: 'image/png', size: 5 * 1024 * 1024 + 1 } as File;
    await expect(uploadImage(port, big)).rejects.toThrow(AVATAR_IMAGE_RULE);
    expect(begins).toEqual([]);
  });

  it('stops when the signal is aborted', async () => {
    const controller = new AbortController();
    const { appended, uploader: port } = uploader(140_000);
    const append = port.append;
    const result = uploadImage({
      ...port,
      append: async (params) => {
        controller.abort();
        return append(params);
      },
    }, pngFile(bytesOf(140_000)), controller.signal);
    await expect(result).rejects.toMatchObject({ name: 'AbortError' });
    expect(appended).toEqual([0]);
  });
});

describe('avatar ports against the Contract Mock', () => {
  it('lists, reads and uploads with the contract examples', async () => {
    const createObjectURL = vi.spyOn(URL, 'createObjectURL').mockImplementation(() => 'blob:contract/1');
    const { connection } = await connectContractMock({ scenario: 'success' });
    const ports = createAvatarPorts({ client: connection.client, methodAccess: connection.methodAccess });
    expect(Object.keys(ports).sort()).toEqual(['list', 'readImage', 'set', 'upload']);

    const listed = await ports.list!([
      'user:alice',
      'agent:a.workeraaaaaaaaaaaaaaaaaaaa',
      'agent:a.revieweraaaaaaaaaaaaaaaaaa',
    ]);
    expect(listed.map((entry) => [entry.key, entry.source, entry.imageId, entry.revision])).toEqual([
      ['user:alice', 'daemon', 'im.alicepictureaaaaaaaaaaaaaa', 3],
      ['agent:a.workeraaaaaaaaaaaaaaaaaaaa', 'daemon', null, 1],
      ['agent:a.revieweraaaaaaaaaaaaaaaaaa', 'default', null, 0],
    ]);

    await expect(ports.readImage!('im.alicepictureaaaaaaaaaaaaaa')).rejects.toThrow('not a JPG or PNG');
    expect(createObjectURL).not.toHaveBeenCalled();

    const picture = new Uint8Array(Buffer.from('ZXhhbXBsZS1ub3QtYS1jcmVkZW50aWFs', 'base64'));
    await expect(ports.upload!(pngFile(picture))).resolves.toEqual({ imageId: 'im.alicepictureaaaaaaaaaaaaaa' });
  });
});
