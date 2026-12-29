/**
 * Decision record (#1478 phone pairing by QR, 2026-12-20; design PR #1480 as a temporary reference):
 * - The pairing QR carries the daemon's `pairingLink` (`mobe://pair?v=1&h&a&k&p&s&e`, built by
 *   `request_catalog/mobile/codec.encode_pairing_link`). This file only unpacks that transport envelope back into
 *   the intro and pairing code JSON (canonical, sorted keys) and hands both to the unchanged Rust bridge through
 *   `importIntro` then `startPairing`; the bridge still validates every field. The phone never sees a short code
 *   or a key it has to copy.
 * - A code that is not a mobe pairing link, or whose session has expired on this phone's clock, is refused before
 *   any bridge call, with copy that says what to do next.
 * - #2136: 扫码配对 opens the full-screen camera and photo picker. Rejections stay inside it; a valid code
 *   closes it and starts the existing bridge flow. The editable device name below the button is optional.
 * - Push one same-document history entry in the opening gesture, never during effect setup. System Back closes
 *   the scanner through popstate. Close and success go back only while the scanner still owns the current entry.
 * - #2401: going back finishes later. A tap before that opens the scanner at once on the entry being left, and
 *   the return then pushes its own entry. Only one return is ever pending, so closing again never leaves the page,
 *   and a return that never arrives leaves the button working.
 */
import { useEffect, useRef, useState } from 'react';
import { Button } from '../../components/primitives';
import { QrCameraScanner, type QrCamera } from '../../components/qr';

const PREFIX = 'mobe://pair?';
const KEYS = ['v', 'h', 'a', 'k', 'p', 's', 'e'] as const;
const TARGET_HOST = /^h\.[a-z2-7]{26}$/;
const ADDRESS = /^tc[A-Za-z0-9_-]+$/;
const NODEKEY = /^nodekey:[0-9a-f]{64}$/;
const SECRET = /^[A-Za-z0-9_-]{43}$/;
const UINT = /^(0|[1-9][0-9]{0,15})$/;

export interface ScannedPairing {
  readonly targetHost: string;
  readonly introCode: string;
  readonly pairingCode: string;
  readonly expiresAtMs: number;
}

export type PairingLinkResult =
  | { readonly ok: true; readonly pairing: ScannedPairing }
  | { readonly ok: false; readonly reason: 'foreign' | 'expired' };

export const PAIRING_SCAN_COPY = {
  foreign: '这不是 mobe 配对二维码。请扫描电脑上「配对手机」显示的二维码。',
  expired: '这个配对二维码已过期。请在电脑上重新生成后再扫。',
} as const;

function canonical(value: Readonly<Record<string, string | number>>): string {
  return JSON.stringify(Object.fromEntries(Object.keys(value).sort().map((key) => [key, value[key]])));
}

export function parsePairingLink(text: string, nowMs: number): PairingLinkResult {
  const foreign = { ok: false, reason: 'foreign' } as const;
  if (!text.startsWith(PREFIX)) return foreign;
  const pairs = text.slice(PREFIX.length).split('&').map((part) => part.split('='));
  if (pairs.length !== KEYS.length || pairs.some((pair, index) => pair.length !== 2 || pair[0] !== KEYS[index])) return foreign;
  const [v, h, a, k, p, s, e] = pairs.map((pair) => pair[1]);
  if (v !== '1' || !TARGET_HOST.test(h) || !ADDRESS.test(a) || !NODEKEY.test(k) || !SECRET.test(s)) return foreign;
  if (!UINT.test(p) || !UINT.test(e)) return foreign;
  const port = Number(p);
  const expiresAtMs = Number(e);
  if (port < 1024 || port > 65535 || !Number.isSafeInteger(expiresAtMs)) return foreign;
  if (expiresAtMs <= nowMs) return { ok: false, reason: 'expired' };
  return {
    ok: true,
    pairing: {
      targetHost: h,
      expiresAtMs,
      introCode: canonical({ v: 1, kind: 'mobe-mobile-intro', targetHost: h, address: a, serverPublic: k, port }),
      pairingCode: canonical({ v: 1, kind: 'mobe-mobile-pairing', targetHost: h, secret: s, expiresAtMs }),
    },
  };
}

export function defaultInstallationName(userAgent: string): string {
  if (/iPhone/.test(userAgent)) return 'iPhone';
  if (/iPad/.test(userAgent)) return 'iPad';
  if (/Android/.test(userAgent)) return 'Android 手机';
  return 'My Phone';
}

export interface MobileScanPairingProps {
  readonly camera: QrCamera;
  readonly busy: boolean;
  readonly installName: string;
  readonly defaultName: string;
  readonly onInstallNameChange: (name: string) => void;
  readonly onScanned: (pairing: ScannedPairing) => void;
  readonly now?: () => number;
}

export function MacPairingLink({ busy, installName, defaultName, onInstallNameChange, onScanned, error }:
  Omit<MobileScanPairingProps, 'camera' | 'now'> & { error?: string }) {
  const [invalid, setInvalid] = useState<string>();
  const input = useRef<HTMLInputElement>(null);
  const message = invalid ?? error;
  return (
    <form className="mobile-shell__form" autoComplete="off" onSubmit={event => {
      event.preventDefault();
      if (!input.current || busy) return;
      const link = input.current.value.trim();
      input.current.value = '';
      if (!link) return;
      const result = parsePairingLink(link, Date.now());
      if (!result.ok) {
        setInvalid(result.reason === 'expired' ? '配对链接已过期，请在目标电脑上重新生成。' : '配对链接无效，请复制完整链接。');
        input.current.focus();
        return;
      }
      setInvalid(undefined);
      onScanned(result.pairing);
    }}>
      <label className="mobile-shell__field">
        <span>配对链接</span>
        <input type="password" ref={input} required disabled={busy} autoComplete="off" spellCheck={false}
          aria-invalid={!!message} aria-describedby={message ? 'remote-pair-error' : undefined} />
      </label>
      {message && <p id="remote-pair-error" role="alert" className="mobile-shell__error">{message}</p>}
      <label className="mobile-shell__field">
        <span>本机设备名称</span>
        <input type="text" value={installName} placeholder={defaultName} maxLength={64} disabled={busy}
          onChange={event => onInstallNameChange(event.target.value)} />
      </label>
      <Button type="submit" variant="primary" disabled={busy}>发起配对</Button>
    </form>
  );
}

let scanSequence = 0;

function pushScanEntry(): string {
  const marker = `${performance.timeOrigin}:${++scanSequence}`;
  window.history.pushState({ ...window.history.state, mobePairingScan: marker }, '');
  return marker;
}

export function MobileScanPairing({
  camera,
  busy,
  installName,
  defaultName,
  onInstallNameChange,
  onScanned,
  now = Date.now,
}: MobileScanPairingProps) {
  const [scanning, setScanning] = useState(false);
  const entry = useRef<string | null>(null);
  const returning = useRef(false);

  useEffect(() => {
    const onPopState = () => {
      const returned = returning.current;
      returning.current = false;
      if (entry.current === null || window.history.state?.mobePairingScan === entry.current) return;
      if (returned) {
        entry.current = pushScanEntry();
        return;
      }
      entry.current = null;
      setScanning(false);
    };
    window.addEventListener('popstate', onPopState);
    return () => {
      window.removeEventListener('popstate', onPopState);
      if (entry.current !== null && !returning.current && window.history.state?.mobePairingScan === entry.current) {
        window.history.back();
      }
      entry.current = null;
    };
  }, []);

  const openScanner = () => {
    if (entry.current !== null) return;
    entry.current = (returning.current ? window.history.state?.mobePairingScan : undefined) ?? pushScanEntry();
    setScanning(true);
  };

  const closeScanner = () => {
    const marker = entry.current;
    entry.current = null;
    setScanning(false);
    if (marker !== null && !returning.current && window.history.state?.mobePairingScan === marker) {
      returning.current = true;
      window.history.back();
    }
  };

  const handleResult = (text: string) => {
    if (entry.current === null || window.history.state?.mobePairingScan !== entry.current) return;
    const result = parsePairingLink(text, now());
    if (!result.ok) return PAIRING_SCAN_COPY[result.reason];
    closeScanner();
    onScanned(result.pairing);
  };

  return (
    <div className="mobile-shell__scan" data-mobile-scan={scanning ? 'scanning' : 'idle'}>
      <Button variant="primary" disabled={busy} onClick={(event) => {
        event.currentTarget.focus({ preventScroll: true });
        openScanner();
      }}>
        扫码配对
      </Button>
      <label className="mobile-shell__field">
        <span>本机设备名称</span>
        <input
          type="text"
          value={installName}
          onChange={(event) => onInstallNameChange(event.target.value)}
          placeholder={defaultName}
          maxLength={64}
        />
      </label>
      {scanning && <QrCameraScanner camera={camera} onResult={handleResult} onClose={closeScanner} />}
    </div>
  );
}
