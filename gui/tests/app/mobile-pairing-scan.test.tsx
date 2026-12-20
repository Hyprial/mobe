/**
 * Decision record (#1478 phone pairing by QR, 2026-12-20):
 * - The link the daemon puts in the QR (contract example of mobile.pair.create) must unpack into the exact intro
 *   and pairing code strings the daemon returned beside it, so the Rust bridge sees the same bytes as a paste.
 * - The scan path runs against a fake QrCamera and a fake bridge; real camera capture on a phone is not measured.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MobileShellRoot, type MobileShellBridge, type MobileShellState } from '../../src/app/backend';
import {
  PAIRING_SCAN_COPY,
  defaultInstallationName,
  parsePairingLink,
} from '../../src/app/backend/mobile-pairing';
import type { QrCamera } from '../../src/components/qr';
import { contractExamples } from '../../src/dev/contract-mock';

type Created = { pairingLink: string; introCode: string; pairingCode: string; targetHost: string; expiresAtMs: number };
const created = contractExamples('mobile.pair.create').find((e) => e.name === 'created')!.result as unknown as Created;

function bridgeFor(initial: MobileShellState) {
  let current = initial;
  const importIntro = vi.fn(async () => current);
  const startPairing = vi.fn(async () => current);
  const bridge: MobileShellBridge = {
    shellState: async () => current,
    importIntro,
    startPairing,
    pollPairing: async () => current,
    connectHost: async () => current,
    switchHost: async () => current,
    disconnectHost: async () => current,
    invoke: (async () => ({})) as MobileShellBridge['invoke'],
  };
  return { bridge, importIntro, startPairing, set: (next: MobileShellState) => { current = next; } };
}

function cameraReturning(text: string): QrCamera {
  let read = false;
  return {
    available: () => true,
    start: async () => () => {},
    readFrame: () => {
      if (read) return null;
      read = true;
      return text;
    },
  };
}

afterEach(() => {
  vi.useRealTimers();
});

describe('pairing link', () => {
  it('unpacks the daemon link into the same intro and pairing codes the daemon returned', () => {
    const result = parsePairingLink(created.pairingLink, created.expiresAtMs - 60_000);
    expect(result).toEqual({
      ok: true,
      pairing: {
        targetHost: created.targetHost,
        expiresAtMs: created.expiresAtMs,
        introCode: created.introCode,
        pairingCode: created.pairingCode,
      },
    });
  });

  it('refuses foreign, malformed and expired codes', () => {
    const now = created.expiresAtMs - 60_000;
    for (const text of [
      'https://example.invalid/pair',
      created.pairingLink.replace('v=1', 'v=2'),
      created.pairingLink.replace('&p=7449', ''),
      `${created.pairingLink}&x=1`,
      created.pairingLink.replace('&p=7449', '&p=80'),
      created.pairingLink.replace(/&s=[^&]+/, '&s=short'),
    ]) {
      expect(parsePairingLink(text, now)).toEqual({ ok: false, reason: 'foreign' });
    }
    expect(parsePairingLink(created.pairingLink, created.expiresAtMs)).toEqual({ ok: false, reason: 'expired' });
  });

  it('defaults the device name to the phone family', () => {
    expect(defaultInstallationName('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)')).toBe('iPhone');
    expect(defaultInstallationName('Mozilla/5.0 (Linux; Android 14; Pixel 8)')).toBe('Android 手机');
    expect(defaultInstallationName('Mozilla/5.0 (Macintosh)')).toBe('My Phone');
  });
});

describe('scan to pair', () => {
  it('imports the intro and starts pairing in one scan, then waits for the computer', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    vi.spyOn(Date, 'now').mockReturnValue(created.expiresAtMs - 60_000);
    const { bridge, importIntro, startPairing, set } = bridgeFor({ status: 'unpaired', hosts: [] });
    importIntro.mockImplementationOnce(async () => {
      const next: MobileShellState = { status: 'unpaired', hosts: [{ targetHost: created.targetHost, label: 'PC', port: 7449, active: false, paired: false }] };
      set(next);
      return next;
    });
    startPairing.mockImplementationOnce(async () => {
      const next: MobileShellState = {
        status: 'pairing_pending', targetHost: created.targetHost, installationName: 'Work Phone',
        expiresAtMs: created.expiresAtMs, daemonVersion: '0.5.6', hosts: [],
      };
      set(next);
      return next;
    });
    render(<MobileShellRoot bridge={bridge} pollIntervalMs={60_000} camera={cameraReturning(created.pairingLink)} renderConnected={() => null} />);
    await act(async () => { await Promise.resolve(); });
    await screen.findByText('配对并连接目标电脑');
    fireEvent.change(screen.getByLabelText('本机设备名称'), { target: { value: 'Work Phone' } });
    fireEvent.click(screen.getByRole('button', { name: '扫码配对' }));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { vi.advanceTimersByTime(300); });
    await screen.findByText('等待目标电脑确认');
    expect(importIntro).toHaveBeenCalledWith(created.introCode, null);
    expect(startPairing).toHaveBeenCalledWith(created.targetHost, created.pairingCode, 'Work Phone');
  });

  it('says so when the code is not a mobe pairing code, without calling the bridge', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const { bridge, importIntro, startPairing } = bridgeFor({ status: 'unpaired', hosts: [] });
    render(<MobileShellRoot bridge={bridge} pollIntervalMs={60_000} camera={cameraReturning('https://example.invalid/')} renderConnected={() => null} />);
    await act(async () => { await Promise.resolve(); });
    await screen.findByText('配对并连接目标电脑');
    fireEvent.click(screen.getByRole('button', { name: '扫码配对' }));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { vi.advanceTimersByTime(300); });
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain(PAIRING_SCAN_COPY.foreign));
    expect(importIntro).not.toHaveBeenCalled();
    expect(startPairing).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '扫码配对' })).toBeTruthy();
  });
});
