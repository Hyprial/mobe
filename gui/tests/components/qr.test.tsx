/**
 * Decision record (#1478 phone pairing QR, 2026-12-20):
 * - The encoder and decoder are checked against each other: the SVG the PC dialog draws (path data) and the module
 *   matrix are rasterised to RGBA pixels and decoded by the same jsQR path the phone camera uses, normal and inverted.
 * - The scanner runs against a fake QrCamera; real camera capture on a phone is not measured here.
 */
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { QR_SCANNER_COPY, QrCameraScanner, QrCode, decodeQrPixels, qrMatrix, type QrCamera, type QrMatrix } from '../../src/components/qr';
import { decodeQrImage } from '../../src/components/qr/qr-image';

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
  vi.restoreAllMocks();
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

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

function visibility() {
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
  return (value: boolean) => {
    hidden.mockReturnValue(value);
    fireEvent(document, new Event('visibilitychange'));
  };
}

function imageInput() {
  return screen.getByRole('dialog').querySelector<HTMLInputElement>('input[type="file"]')!;
}

describe('gallery decoding', () => {
  it.each([false, true])('releases bitmap and canvas when the pixel read fails: %s', async (failed) => {
    const close = vi.fn();
    vi.stubGlobal('createImageBitmap', vi.fn(async () => ({ width: 640, height: 480, close })));
    const canvases: HTMLCanvasElement[] = [];
    const context = {
      fillRect: vi.fn(),
      drawImage: vi.fn(),
      getImageData: () => {
        if (failed) throw new Error('Pixel read failed');
        return { data: new Uint8ClampedArray(640 * 480 * 4).fill(255) };
      },
    };
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function (this: HTMLCanvasElement) {
      canvases.push(this);
      return context as unknown as CanvasRenderingContext2D;
    });
    try {
      const result = decodeQrImage(new File(['image'], 'image.png'));
      if (failed) await expect(result).rejects.toThrow('Pixel read failed');
      else await expect(result).resolves.toBeNull();
      expect(close).toHaveBeenCalledTimes(1);
      expect(canvases.map(({ width, height }) => [width, height])).toEqual([[0, 0]]);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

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
    const unsupported = screen.getByRole('alert');
    expect(within(unsupported).getByRole('heading', { name: QR_SCANNER_COPY.unsupported.title })).toBeTruthy();
    expect(within(unsupported).getByText(QR_SCANNER_COPY.unsupported.description)).toBeTruthy();
    unmount();
    const denied = fakeCamera({ start: async () => { throw Object.assign(new Error('denied'), { name: 'NotAllowedError' }); } });
    render(<QrCameraScanner camera={denied} onResult={vi.fn()} onClose={vi.fn()} />);
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByRole('heading', { name: '没有相机权限' })).toBeTruthy();
    expect(within(alert).getByText('请在系统设置中允许访问相机，再重新扫码；也可以从相册选图。')).toBeTruthy();
    expect(screen.getAllByRole('alert')).toEqual([alert]);
  });

  it('stops the camera when closed before a code is found', async () => {
    const camera = fakeCamera();
    const { unmount } = render(<QrCameraScanner camera={camera} onResult={vi.fn()} onClose={vi.fn()} />);
    await act(async () => {});
    unmount();
    expect(camera.stopped()).toBe(1);
  });

  it.each([
    ['NotAllowedError', QR_SCANNER_COPY.denied],
    ['NotFoundError', QR_SCANNER_COPY.noCamera],
    ['NotReadableError', QR_SCANNER_COPY.failed],
  ])('keeps %s through a return from the gallery and retries only on reopening', async (name, copy) => {
    const setHidden = visibility();
    const start = vi.fn().mockRejectedValueOnce(new DOMException('Camera unavailable', name)).mockResolvedValueOnce(vi.fn());
    const camera = fakeCamera({ start });
    const { unmount } = render(<QrCameraScanner camera={camera} onResult={vi.fn()} onClose={() => unmount()} />);
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByRole('heading', { name: copy.title })).toBeInTheDocument();
    expect(within(alert).getByText(copy.description)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '从相册选择' })).toBeEnabled();
    await act(async () => { setHidden(true); setHidden(false); });
    expect(start).toHaveBeenCalledTimes(1);
    expect(alert).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '关闭相机' }));
    render(<QrCameraScanner camera={camera} onResult={vi.fn()} onClose={vi.fn()} />);
    expect(await screen.findByText(QR_SCANNER_COPY.scanning)).toBeInTheDocument();
    expect(start).toHaveBeenCalledTimes(2);
  });

  it.each([
    ['NotAllowedError', QR_SCANNER_COPY.denied.title],
    ['AbortError', QR_SCANNER_COPY.failed.title],
  ])('keeps a pending %s that was not caused by pausing the video', async (error, title) => {
    const setHidden = visibility();
    const permission = deferred<() => void>();
    const start = vi.fn().mockReturnValueOnce(permission.promise).mockResolvedValueOnce(vi.fn());
    render(<QrCameraScanner camera={fakeCamera({ start })} onResult={vi.fn()} onClose={vi.fn()} />);
    await act(async () => {});
    await act(async () => { setHidden(true); setHidden(false); });
    expect(start).toHaveBeenCalledTimes(1);
    await act(async () => { permission.reject(new DOMException('Request failed', error)); });
    expect(start).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('heading', { name: title })).toBeInTheDocument();
  });

  it('uses a late permission grant without asking again when back in the foreground', async () => {
    const setHidden = visibility();
    const permission = deferred<() => void>();
    const stop = vi.fn();
    const start = vi.fn().mockReturnValueOnce(permission.promise).mockResolvedValueOnce(vi.fn());
    const { unmount } = render(<QrCameraScanner camera={fakeCamera({ start })} onResult={vi.fn()} onClose={vi.fn()} />);
    await act(async () => {});
    await act(async () => { setHidden(true); setHidden(false); permission.resolve(stop); });
    expect(start).toHaveBeenCalledTimes(1);
    expect(stop).not.toHaveBeenCalled();
    expect(screen.getByRole('status')).toHaveTextContent(QR_SCANNER_COPY.scanning);
    unmount();
    expect(stop).toHaveBeenCalledTimes(1);
  });

  it('reopens a pending playback that was actively paused while hidden', async () => {
    const setHidden = visibility();
    const playback = deferred<() => void>();
    const stop = vi.fn();
    const start = vi.fn<QrCamera['start']>().mockImplementationOnce(async (video) => {
      video.srcObject = {} as MediaStream;
      return playback.promise;
    }).mockResolvedValueOnce(stop);
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {
      playback.reject(new DOMException('Playback paused', 'AbortError'));
    });
    render(<QrCameraScanner camera={fakeCamera({ start })} onResult={vi.fn()} onClose={vi.fn()} />);
    await act(async () => {});
    await act(async () => { setHidden(true); });
    expect(start).toHaveBeenCalledTimes(1);
    await act(async () => { setHidden(false); });
    expect(start).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('status')).toHaveTextContent(QR_SCANNER_COPY.scanning);
  });

  it.each(['ended', 'paused'])('recovers a %s video once and stops when it fails again before a playable frame', async (interruption) => {
    vi.useFakeTimers();
    const tracks = [{ readyState: 'live', muted: false }, { readyState: 'live', muted: false }, { readyState: 'live', muted: false }];
    const stops = tracks.map(() => vi.fn());
    let paused = false;
    let readyState = 2;
    const start = vi.fn(async (video: HTMLVideoElement) => {
      const index = start.mock.calls.length - 1;
      video.srcObject = { getVideoTracks: () => [tracks[index]] } as unknown as MediaStream;
      return () => { stops[index](); video.srcObject = null; };
    });
    vi.spyOn(HTMLMediaElement.prototype, 'paused', 'get').mockImplementation(() => paused);
    vi.spyOn(HTMLMediaElement.prototype, 'readyState', 'get').mockImplementation(() => readyState);
    const readFrame = vi.fn(() => null);
    render(<QrCameraScanner camera={fakeCamera({ start, readFrame })} onResult={vi.fn()} onClose={vi.fn()} />);
    const tick = async (ms = 250) => { await act(async () => { vi.advanceTimersByTime(ms); }); };
    await act(async () => {});
    await tick();
    expect(readFrame).toHaveBeenCalledTimes(1);

    tracks[0].readyState = 'ended';
    readyState = 1;
    await tick();
    expect(start).toHaveBeenCalledTimes(2);
    expect(stops[0]).toHaveBeenCalledTimes(1);
    readyState = 2;
    await tick();
    expect(readFrame).toHaveBeenCalledTimes(2);

    tracks[1].readyState = 'ended';
    readyState = 1;
    await tick();
    expect(start).toHaveBeenCalledTimes(3);
    expect(stops[1]).toHaveBeenCalledTimes(1);
    tracks[2].readyState = interruption === 'ended' ? 'ended' : 'live';
    paused = interruption === 'paused';
    await tick(2500);
    expect(stops[2]).toHaveBeenCalledTimes(1);
    expect(start).toHaveBeenCalledTimes(3);
    expect(readFrame).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('heading', { name: QR_SCANNER_COPY.failed.title })).toBeInTheDocument();
  });

  it('releases late camera authorization after the user closes the dialog', async () => {
    const grant = deferred<() => void>();
    const stop = vi.fn();
    const start = vi.fn(() => grant.promise);
    const readFrame = vi.fn(() => LINK);
    const onResult = vi.fn();
    const camera = fakeCamera({ start, readFrame });
    const { unmount } = render(<QrCameraScanner camera={camera} onResult={onResult} onClose={() => unmount()} />);
    await act(async () => {});
    expect(start).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: '关闭相机' }));
    await act(async () => { grant.resolve(stop); });
    expect(stop).toHaveBeenCalledTimes(1);
    expect(readFrame).not.toHaveBeenCalled();
    expect(onResult).not.toHaveBeenCalled();
  });

  it('stops in the background and opens a fresh stream when visible again', async () => {
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
    const stopFirst = vi.fn();
    const stopSecond = vi.fn();
    const start = vi.fn().mockResolvedValueOnce(stopFirst).mockResolvedValueOnce(stopSecond);
    const camera = fakeCamera({ start });
    try {
      const { unmount } = render(<QrCameraScanner camera={camera} onResult={vi.fn()} onClose={vi.fn()} />);
      await act(async () => {});
      hidden.mockReturnValue(true);
      fireEvent(document, new Event('visibilitychange'));
      expect(stopFirst).toHaveBeenCalledTimes(1);
      expect(start).toHaveBeenCalledTimes(1);
      hidden.mockReturnValue(false);
      await act(async () => { fireEvent(document, new Event('visibilitychange')); });
      expect(start).toHaveBeenCalledTimes(2);
      expect(screen.getByRole('status')).toHaveTextContent(QR_SCANNER_COPY.scanning);
      unmount();
      expect(stopSecond).toHaveBeenCalledTimes(1);
    } finally {
      hidden.mockRestore();
    }
  });

  it('lets the camera hint expire only after the code leaves view and announces it again when it returns', async () => {
    vi.useFakeTimers();
    let frame: string | null = 'foreign';
    const onResult = vi.fn(() => '二维码不适用');
    render(<QrCameraScanner camera={fakeCamera({ readFrame: () => frame })} onResult={onResult} onClose={vi.fn()} />);
    await act(async () => {});
    await act(async () => { vi.advanceTimersByTime(4000); });
    expect(onResult).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('alert')).toHaveTextContent('二维码不适用');
    frame = null;
    await act(async () => { vi.advanceTimersByTime(2750); });
    expect(screen.getByRole('alert')).toHaveTextContent('二维码不适用');
    await act(async () => { vi.advanceTimersByTime(300); });
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByRole('status')).toHaveTextContent(QR_SCANNER_COPY.scanning);
    frame = 'foreign';
    await act(async () => { vi.advanceTimersByTime(250); });
    expect(onResult).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('alert')).toHaveTextContent('二维码不适用');
  });

  it('ignores invalid camera results during photo decoding and preserves the photo error over time', async () => {
    vi.useFakeTimers();
    let frame: string | null = 'camera-code';
    const image = deferred<string>();
    const onResult = vi.fn((text: string) => text === 'camera-code' ? '相机码不适用' : '图片码不适用');
    render(<QrCameraScanner camera={fakeCamera({ readFrame: () => frame })} decodeImage={() => image.promise} onResult={onResult} onClose={vi.fn()} />);
    await act(async () => {});
    fireEvent.change(imageInput(), { target: { files: [new File(['picture'], 'picture.png')] } });
    await act(async () => { vi.advanceTimersByTime(250); });
    expect(screen.getByRole('status')).toHaveTextContent(QR_SCANNER_COPY.readingImage);
    expect(screen.queryByRole('alert')).toBeNull();
    frame = null;
    await act(async () => { image.resolve('photo-code'); });
    await act(async () => { vi.advanceTimersByTime(4000); });
    expect(screen.getByRole('alert')).toHaveTextContent('图片码不适用');
    frame = 'camera-code';
    await act(async () => { vi.advanceTimersByTime(250); });
    expect(screen.getByRole('alert')).toHaveTextContent('相机码不适用');
  });

  it('anchors the gallery input beside the action and excludes it from keyboard navigation', () => {
    render(<QrCameraScanner camera={fakeCamera({ available: () => false })} onResult={vi.fn()} onClose={vi.fn()} />);
    const input = imageInput();
    const picker = screen.getByRole('button', { name: '从相册选择' });
    expect(input.hidden).toBe(false);
    expect(input.tabIndex).toBe(-1);
    expect(input).toHaveAttribute('aria-hidden', 'true');
    expect(input.parentElement).toContainElement(picker);
    const click = vi.spyOn(input, 'click');
    fireEvent.click(picker);
    expect(click).toHaveBeenCalledTimes(1);
  });

  it('keeps the latest image when two reads resolve out of order', async () => {
    const older = deferred<string>();
    const newer = deferred<string>();
    const decodeImage = vi.fn().mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise);
    const onResult = vi.fn();
    const camera = fakeCamera({ available: () => false });
    render(<QrCameraScanner camera={camera} decodeImage={decodeImage} onResult={onResult} onClose={vi.fn()} />);
    const input = screen.getByRole('dialog').querySelector('input[type="file"]')!;
    fireEvent.change(input, { target: { files: [new File(['older'], 'older.png')] } });
    fireEvent.change(input, { target: { files: [new File(['newer'], 'newer.png')] } });
    await act(async () => { older.resolve('older'); });
    expect(onResult).not.toHaveBeenCalled();
    expect(screen.getByRole('status')).toHaveTextContent(QR_SCANNER_COPY.readingImage);
    await act(async () => { newer.resolve('newer'); });
    expect(onResult.mock.calls).toEqual([['newer']]);
  });

  it('keeps the latest failure and accepts a different code after repeated invalid frames', async () => {
    vi.useFakeTimers();
    const frames = ['foreign', 'foreign', 'foreign', LINK];
    const camera = fakeCamera({ readFrame: () => frames.shift() ?? null });
    const onResult = vi.fn((text: string) => text === 'foreign' ? '二维码不适用' : undefined);
    render(<QrCameraScanner camera={camera} decodeImage={async () => null} onResult={onResult} onClose={vi.fn()} />);
    await act(async () => {});
    await act(async () => { vi.advanceTimersByTime(500); });
    expect(onResult.mock.calls).toEqual([['foreign']]);
    expect(screen.getByRole('alert')).toHaveTextContent('二维码不适用');
    const input = screen.getByRole('dialog').querySelector('input[type="file"]')!;
    await act(async () => { fireEvent.change(input, { target: { files: [new File(['picture'], 'picture.png')] } }); });
    expect(screen.getByRole('alert')).toHaveTextContent(QR_SCANNER_COPY.noQr);
    await act(async () => { vi.advanceTimersByTime(250); });
    expect(onResult.mock.calls).toEqual([['foreign']]);
    expect(screen.getByRole('alert')).toHaveTextContent(QR_SCANNER_COPY.noQr);
    await act(async () => { vi.advanceTimersByTime(250); });
    expect(onResult.mock.calls).toEqual([['foreign'], [LINK]]);
    expect(camera.stopped()).toBe(1);
  });
});
