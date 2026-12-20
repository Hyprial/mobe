/**
 * Decision record (#1478 phone pairing QR, 2026-12-20):
 * - Scanner approach: the WebView's own camera (getUserMedia) plus the jsQR decoder, not the Tauri barcode-scanner
 *   plugin. The mobile packagers assemble the iOS bundle and the Android Gradle project by hand and never build a
 *   plugin's Swift or Kotlin half; wry already grants WebView camera requests (Android asks for the CAMERA runtime
 *   permission, iOS shows the system prompt driven by NSCameraUsageDescription). getUserMedia is on Safari 11+ and
 *   Android WebView 53+, under the Safari 16 / WebView 113 floor.
 * - The camera is a port (`QrCamera`) so tests and a future native scanner can replace it; the component only runs
 *   the start → read frames → stop loop and maps refusals to copy the user can act on.
 * - Frames are read about four times a second and downscaled to 640 px wide; the stream stops on success, on close
 *   and on unmount, so the camera light never stays on behind the pairing page.
 */
import { useEffect, useRef, useState } from 'react';
import { Button } from '../primitives';
import { decodeQrPixels } from './qr-matrix';

export interface QrCamera {
  readonly available: () => boolean;
  readonly start: (video: HTMLVideoElement) => Promise<() => void>;
  readonly readFrame: (video: HTMLVideoElement) => string | null;
}

export const QR_SCANNER_COPY = {
  unsupported: '这台设备不能在 App 里打开相机。请改用下方的手动配对。',
  denied: '没有相机权限。请到系统设置里允许 mobe 使用相机，或改用手动配对。',
  noCamera: '找不到可用的相机。请改用手动配对。',
  failed: '相机没有打开。请重试，或改用手动配对。',
  starting: '正在打开相机…',
  scanning: '把电脑屏幕上的配对二维码放进取景框。',
} as const;

const FRAME_INTERVAL_MS = 250;
const MAX_FRAME_WIDTH = 640;

function cameraFailure(error: unknown): string {
  const name = error instanceof Error || (typeof error === 'object' && error !== null && 'name' in error)
    ? String((error as { name?: unknown }).name)
    : '';
  if (name === 'NotAllowedError' || name === 'SecurityError') return QR_SCANNER_COPY.denied;
  if (name === 'NotFoundError' || name === 'OverconstrainedError') return QR_SCANNER_COPY.noCamera;
  return QR_SCANNER_COPY.failed;
}

export function browserQrCamera(): QrCamera {
  let canvas: HTMLCanvasElement | null = null;
  return {
    available: () => typeof navigator !== 'undefined' && typeof navigator.mediaDevices?.getUserMedia === 'function',
    start: async (video) => {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: false, video: { facingMode: { ideal: 'environment' } } });
      video.muted = true;
      video.setAttribute('playsinline', 'true');
      video.srcObject = stream;
      try {
        await video.play();
      } catch (error) {
        stream.getTracks().forEach((track) => track.stop());
        throw error;
      }
      return () => {
        stream.getTracks().forEach((track) => track.stop());
        video.srcObject = null;
      };
    },
    readFrame: (video) => {
      if (!video.videoWidth || !video.videoHeight) return null;
      const scale = Math.min(1, MAX_FRAME_WIDTH / video.videoWidth);
      const width = Math.round(video.videoWidth * scale);
      const height = Math.round(video.videoHeight * scale);
      canvas ??= document.createElement('canvas');
      canvas.width = width;
      canvas.height = height;
      const context = canvas.getContext('2d', { willReadFrequently: true });
      if (!context) return null;
      context.drawImage(video, 0, 0, width, height);
      return decodeQrPixels(context.getImageData(0, 0, width, height).data, width, height);
    },
  };
}

export interface QrCameraScannerProps {
  readonly camera: QrCamera;
  readonly onResult: (text: string) => void;
  readonly onClose: () => void;
}

export function QrCameraScanner({ camera, onResult, onClose }: QrCameraScannerProps) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const resultRef = useRef(onResult);
  resultRef.current = onResult;
  const [status, setStatus] = useState<{ kind: 'starting' | 'scanning' } | { kind: 'error'; message: string }>(
    () => (camera.available() ? { kind: 'starting' } : { kind: 'error', message: QR_SCANNER_COPY.unsupported }),
  );

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !camera.available()) return undefined;
    let stop: (() => void) | null = null;
    let timer: ReturnType<typeof setInterval> | null = null;
    let done = false;
    const finish = () => {
      done = true;
      if (timer !== null) clearInterval(timer);
      stop?.();
      stop = null;
    };
    camera.start(video).then(
      (release) => {
        if (done) {
          release();
          return;
        }
        stop = release;
        setStatus({ kind: 'scanning' });
        timer = setInterval(() => {
          const text = camera.readFrame(video);
          if (text !== null && !done) {
            finish();
            resultRef.current(text);
          }
        }, FRAME_INTERVAL_MS);
      },
      (error: unknown) => {
        if (!done) setStatus({ kind: 'error', message: cameraFailure(error) });
      },
    );
    return finish;
  }, [camera]);

  return (
    <section className="qr-scanner" aria-label="扫描配对二维码" data-qr-scanner={status.kind}>
      <div className="qr-scanner__viewport">
        <video ref={videoRef} className="qr-scanner__video" muted playsInline aria-hidden="true" />
        <span className="qr-scanner__frame" aria-hidden="true" />
      </div>
      <p className={status.kind === 'error' ? 'qr-scanner__error' : 'qr-scanner__hint'} role={status.kind === 'error' ? 'alert' : 'status'}>
        {status.kind === 'error' ? status.message : QR_SCANNER_COPY[status.kind]}
      </p>
      <Button variant="secondary" onClick={onClose}>关闭相机</Button>
    </section>
  );
}
