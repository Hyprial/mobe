/**
 * Decision record (#1478 phone pairing QR, 2026-12-20):
 * - The encoder and decoder are checked against each other: the SVG the PC dialog draws (path data) and the module
 *   matrix are rasterised to RGBA pixels and decoded by the same jsQR path the phone camera uses, normal and inverted.
 * - The scanner runs against a fake QrCamera; real camera capture on a phone is not measured here.
 */
import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { QR_SCANNER_COPY, QrCameraScanner, QrCode, decodeQrPixels, qrMatrix, type QrCamera, type QrMatrix } from '../../src/components/qr';

const LINK = `mobe://pair?v=1&h=h.g6emb5da7ocvmy7ms74nhhexwz&a=tcEXAMPLEADDRESS&k=nodekey:${'0'.repeat(63)}1&p=7449&s=EXAMPLE${'x'.repeat(36)}&e=1794412800000`;

function rasterise(matrix: QrMatrix, scale: number, margin: number, invert = false) {
  const extent = (matrix.length + margin * 2) * scale;
  const pixels = new Uint8ClampedArray(extent * extent * 4);
  for (let y = 0; y < extent; y += 1) {
    for (let x = 0; x < extent; x += 1) {
      const row = Math.floor(y / scale) - margin;
      const col = Math.floor(x / scale) - margin;
      const dark = row >= 0 && col >= 0 && row < matrix.length && col < matrix.length && matrix[row][col];
      const value = dark !== invert ? 0 : 255;
      pixels.set([value, value, value, 255], (y * extent + x) * 4);
    }
  }
  return { pixels, extent };
}

function matrixFromSvgPath(d: string, size: number, margin: number): boolean[][] {
  const matrix = Array.from({ length: size }, () => Array<boolean>(size).fill(false));
  for (const match of d.matchAll(/M(\d+) (\d+)h1v1h-1z/g)) {
    matrix[Number(match[2]) - margin][Number(match[1]) - margin] = true;
  }
  return matrix;
}

afterEach(() => {
  vi.useRealTimers();
});

describe('pairing QR encode and decode', () => {
  it('decodes the matrix the GUI encodes, normal and inverted', () => {
    const matrix = qrMatrix(LINK);
    expect(matrix.length).toBeLessThanOrEqual(61);
    const normal = rasterise(matrix, 4, 4);
    expect(decodeQrPixels(normal.pixels, normal.extent, normal.extent)).toBe(LINK);
    const inverted = rasterise(matrix, 4, 4, true);
    expect(decodeQrPixels(inverted.pixels, inverted.extent, inverted.extent)).toBe(LINK);
  });

  it('draws exactly that matrix in the SVG, in the QR colour tokens', () => {
    render(<QrCode value={LINK} label="配对二维码" />);
    const svg = screen.getByRole('img', { name: '配对二维码' });
    const size = qrMatrix(LINK).length;
    expect(svg.getAttribute('viewBox')).toBe(`0 0 ${size + 8} ${size + 8}`);
    const path = svg.querySelector('path')!;
    expect(path.style.fill).toBe('var(--ui-qr-dark)');
    const drawn = matrixFromSvgPath(path.getAttribute('d')!, size, 4);
    const { pixels, extent } = rasterise(drawn, 4, 4);
    expect(decodeQrPixels(pixels, extent, extent)).toBe(LINK);
  });

  it('greys an expired code out without changing its size', () => {
    render(<QrCode value={LINK} label="已过期的配对二维码" dimmed size={200} />);
    const svg = screen.getByRole('img', { name: '已过期的配对二维码' });
    expect(svg.getAttribute('width')).toBe('200');
    expect(svg.querySelector('path')!.getAttribute('opacity')).toBe('0.18');
  });
});

function fakeCamera(overrides: Partial<QrCamera> = {}): QrCamera & { stopped: () => number } {
  let stops = 0;
  return {
    available: () => true,
    start: async () => () => { stops += 1; },
    readFrame: () => null,
    ...overrides,
    stopped: () => stops,
  };
}

describe('QrCameraScanner', () => {
  it('reports the first decoded frame once and stops the camera', async () => {
    vi.useFakeTimers();
    const frames = [null, LINK, 'second'];
    const camera = fakeCamera({ readFrame: () => frames.shift() ?? null });
    const onResult = vi.fn();
    render(<QrCameraScanner camera={camera} onResult={onResult} onClose={vi.fn()} />);
    await act(async () => { await Promise.resolve(); });
    expect(screen.getByRole('status').textContent).toBe(QR_SCANNER_COPY.scanning);
    await act(async () => { vi.advanceTimersByTime(1000); });
    expect(onResult).toHaveBeenCalledTimes(1);
    expect(onResult).toHaveBeenCalledWith(LINK);
    expect(camera.stopped()).toBe(1);
  });

  it('says what to do when there is no camera API or the permission is refused', async () => {
    const { unmount } = render(<QrCameraScanner camera={fakeCamera({ available: () => false })} onResult={vi.fn()} onClose={vi.fn()} />);
    expect(screen.getByRole('alert').textContent).toBe(QR_SCANNER_COPY.unsupported);
    unmount();
    const denied = fakeCamera({ start: async () => { throw Object.assign(new Error('denied'), { name: 'NotAllowedError' }); } });
    render(<QrCameraScanner camera={denied} onResult={vi.fn()} onClose={vi.fn()} />);
    expect((await screen.findByRole('alert')).textContent).toBe(QR_SCANNER_COPY.denied);
  });

  it('stops the camera when closed before a code is found', async () => {
    const camera = fakeCamera();
    const { unmount } = render(<QrCameraScanner camera={camera} onResult={vi.fn()} onClose={vi.fn()} />);
    await act(async () => { await Promise.resolve(); });
    unmount();
    expect(camera.stopped()).toBe(1);
  });
});
