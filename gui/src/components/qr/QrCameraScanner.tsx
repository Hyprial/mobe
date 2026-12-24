/**
 * Decision record (#1478, #2136, 2026-12-23):
 * - Keep the injectable WebView camera and local jsQR decoder. The full-screen dialog also accepts a photo via
 *   the platform picker. Both sources use one result callback, which returns copy for a rejected code.
 * - Read frames at 250 ms and at most 640 px wide. A rejected camera code is reported again only after it
 *   leaves view. Accepting a code, leaving the foreground, or unmounting releases the stream.
 * - Serialize startup across visibility changes and keep failures until the dialog reopens. A foreground
 *   interruption allows one recovery until another playable frame. Defer startup through StrictMode replay.
 * - Keep scanner controls in a fixed dark palette over the camera. When the camera is unavailable, center the
 *   recovery action and announce the title and advice together in one alert.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { Button, Dialog } from '../primitives';
import { decodeQrImage, type QrImageDecoder } from './qr-image';
import { decodeQrPixels } from './qr-matrix';

export interface QrCamera {
  readonly available: () => boolean;
  readonly start: (video: HTMLVideoElement) => Promise<() => void>;
  readonly readFrame: (video: HTMLVideoElement) => string | null;
}

export const QR_SCANNER_COPY = {
  unsupported: { title: '这台设备无法打开相机', description: '请从相册选择二维码。' },
  denied: { title: '没有相机权限', description: '请在系统设置中允许访问相机，再重新扫码；也可以从相册选图。' },
  noCamera: { title: '找不到相机', description: '请从相册选择二维码。' },
  failed: { title: '相机没有打开', description: '请关闭后重试，或从相册选择二维码。' },
  starting: '正在打开相机…',
  scanning: '对准电脑上的配对二维码。',
  readingImage: '正在识别图片…',
  noQr: '图片里没找到二维码。请换一张清晰的图片。',
  unreadableImage: '无法打开这张图片。可以先截屏，再选截图。',
} as const;

const FRAME_INTERVAL_MS = 250;
const CAMERA_CODE_TIMEOUT_MS = 3000;
const MAX_FRAME_WIDTH = 640;
const CAMERA_VIEW_INACTIVE = Symbol('Camera view inactive');

type CameraFailureCopy = { readonly title: string; readonly description: string };
type CameraStatus = { kind: 'starting' | 'scanning' } | { kind: 'error'; message: CameraFailureCopy };
type ResultError = { source: 'camera' | 'image'; message: string };

function errorName(error: unknown): string {
  return typeof error === 'object' && error !== null && 'name' in error ? String(error.name) : '';
}

function cameraFailure(error: unknown): CameraFailureCopy {
  const name = errorName(error);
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
      const stop = () => {
        stream.getTracks().forEach((track) => track.stop());
        if (video.srcObject === stream) video.srcObject = null;
      };
      try {
        if (!video.isConnected || document.hidden) throw CAMERA_VIEW_INACTIVE;
        video.muted = true;
        video.setAttribute('playsinline', 'true');
        video.srcObject = stream;
        await video.play();
      } catch (error) {
        stop();
        throw error;
      }
      return stop;
    },
    readFrame: (video) => {
      if (video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA || !video.videoWidth || !video.videoHeight) return null;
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
  readonly decodeImage?: QrImageDecoder;
  readonly onResult: (text: string) => string | void;
  readonly onClose: () => void;
}

export function QrCameraScanner({ camera, decodeImage = decodeQrImage, onResult, onClose }: QrCameraScannerProps) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const imageInput = useRef<HTMLInputElement>(null);
  const imageAttempt = useRef(0);
  const stopCamera = useRef<(() => void) | null>(null);
  const resultRef = useRef(onResult);
  resultRef.current = onResult;
  const finished = useRef(false);
  const decodingImage = useRef(false);
  const [status, setStatus] = useState<CameraStatus>(
    () => (camera.available() ? { kind: 'starting' } : { kind: 'error', message: QR_SCANNER_COPY.unsupported }),
  );
  const [resultError, setResultError] = useState<ResultError | null>(null);
  const [readingImage, setReadingImage] = useState(false);

  const finish = useCallback(() => {
    finished.current = true;
    stopCamera.current?.();
  }, []);

  useEffect(() => {
    const video = videoRef.current;
    if (!video) return;
    if (!camera.available()) {
      setStatus({ kind: 'error', message: QR_SCANNER_COPY.unsupported });
      return;
    }

    let disposed = false;
    let pageActive = true;
    let pending = false;
    let playbackCancelled = false;
    let failed = false;
    let recovering = false;
    let release: (() => void) | null = null;
    let timer: ReturnType<typeof setInterval> | undefined;
    let lastRejectedCode: string | undefined;
    let codeTimeout: ReturnType<typeof setTimeout> | undefined;
    const active = () => !disposed && !finished.current;
    const foreground = () => pageActive && !document.hidden;
    const stop = () => {
      clearInterval(timer);
      if (pending && video.srcObject) {
        playbackCancelled = true;
        video.pause();
      }
      release?.();
      release = null;
    };
    const fail = (message: CameraFailureCopy) => {
      failed = true;
      setStatus({ kind: 'error', message });
    };
    stopCamera.current = stop;

    const refreshCodeTimeout = () => {
      clearTimeout(codeTimeout);
      codeTimeout = setTimeout(() => {
        lastRejectedCode = undefined;
        setResultError((current) => current?.source === 'camera' ? null : current);
      }, CAMERA_CODE_TIMEOUT_MS);
    };

    const scanFrame = (track: MediaStreamTrack | undefined) => {
      if (track) {
        if (track.readyState === 'ended' || video.paused) {
          stop();
          if (recovering) fail(QR_SCANNER_COPY.failed);
          else {
            recovering = true;
            void start();
          }
          return;
        }
        if (track.muted || video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) return;
        recovering = false;
      }
      const text = camera.readFrame(video)?.trim();
      if (!text) return;
      if (text === lastRejectedCode) {
        refreshCodeTimeout();
        return;
      }
      const error = resultRef.current(text);
      if (typeof error !== 'string') finish();
      else if (!decodingImage.current) {
        lastRejectedCode = text;
        refreshCodeTimeout();
        setResultError({ source: 'camera', message: error });
      }
    };

    const start = async () => {
      if (!active() || !foreground() || pending || release || failed) return;
      pending = true;
      playbackCancelled = false;
      let retry = false;
      setStatus({ kind: 'starting' });
      try {
        const closeStream = await camera.start(video);
        if (!active() || !foreground() || playbackCancelled) {
          closeStream();
          retry = true;
          return;
        }
        release = closeStream;
        const stream = video.srcObject;
        const track = stream && 'getVideoTracks' in stream ? stream.getVideoTracks()[0] : undefined;
        setStatus({ kind: 'scanning' });
        timer = setInterval(() => scanFrame(track), FRAME_INTERVAL_MS);
      } catch (error) {
        retry = error === CAMERA_VIEW_INACTIVE || (playbackCancelled && errorName(error) === 'AbortError');
        if (active() && !retry) fail(cameraFailure(error));
      } finally {
        pending = false;
        if (retry) void start();
      }
    };

    const syncVisibility = () => {
      if (document.hidden) stop();
      else void start();
    };
    const pageHidden = () => {
      pageActive = false;
      stop();
    };
    const pageShown = () => {
      pageActive = true;
      syncVisibility();
    };
    document.addEventListener('visibilitychange', syncVisibility);
    window.addEventListener('pagehide', pageHidden);
    window.addEventListener('pageshow', pageShown);
    void Promise.resolve().then(start);
    return () => {
      disposed = true;
      stopCamera.current = null;
      stop();
      clearTimeout(codeTimeout);
      document.removeEventListener('visibilitychange', syncVisibility);
      window.removeEventListener('pagehide', pageHidden);
      window.removeEventListener('pageshow', pageShown);
    };
  }, [camera, finish]);

  const readImage = async (file: File) => {
    const attempt = ++imageAttempt.current;
    decodingImage.current = true;
    setResultError(null);
    setReadingImage(true);
    let text: string | null = null;
    let error: string = QR_SCANNER_COPY.noQr;
    try {
      text = await decodeImage(file);
    } catch {
      error = QR_SCANNER_COPY.unreadableImage;
    }
    if (!imageInput.current || finished.current || attempt !== imageAttempt.current) return;
    decodingImage.current = false;
    setReadingImage(false);
    const message = text === null ? error : resultRef.current(text.trim());
    if (typeof message === 'string') setResultError({ source: 'image', message });
    else finish();
  };

  const close = () => {
    finish();
    onClose();
  };
  const cameraError = status.kind === 'error' ? status.message : null;

  return (
    <Dialog open title="扫描配对二维码" closeLabel="关闭相机" onClose={close} className="qr-scanner">
      <div className="qr-scanner__content" data-qr-scanner={status.kind}>
        <video ref={videoRef} className="qr-scanner__video" muted playsInline aria-hidden="true" />
        <div className="qr-scanner__viewfinder" aria-hidden="true">
          {!cameraError && <span className="qr-scanner__frame" />}
        </div>
        <div className="qr-scanner__controls">
          {cameraError && (
            <div className="qr-scanner__camera-error" role="alert">
              <h3>{cameraError.title}</h3>
              <p>{cameraError.description}</p>
            </div>
          )}
          {readingImage ? (
            <p role="status">{QR_SCANNER_COPY.readingImage}</p>
          ) : resultError ? (
            <p className="qr-scanner__error" role="alert">{resultError.message}</p>
          ) : status.kind !== 'error' && (
            <p role="status">{QR_SCANNER_COPY[status.kind]}</p>
          )}
          <div className="qr-scanner__gallery">
            <input
              ref={imageInput}
              className="qr-scanner__image-input"
              type="file"
              accept="image/*"
              aria-hidden="true"
              tabIndex={-1}
              onChange={(event) => {
                const file = event.currentTarget.files?.[0];
                event.currentTarget.value = '';
                if (file) void readImage(file);
              }}
            />
            <Button
              variant={cameraError ? 'primary' : 'secondary'}
              onClick={() => imageInput.current?.click()}
            >
              从相册选择
            </Button>
          </div>
        </div>
      </div>
    </Dialog>
  );
}
