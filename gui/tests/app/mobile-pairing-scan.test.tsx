/**
 * Decision record (#1478 phone pairing by QR, 2026-12-20):
 * - The link the daemon puts in the QR (contract example of mobile.pair.create) must unpack into the exact intro
 *   and pairing code strings the daemon returned beside it, so the Rust bridge sees the same bytes as a paste.
 * - The scan path runs against a fake QrCamera and a fake bridge; real camera capture on a phone is not measured.
 */
import { StrictMode } from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { decodeQrImage } from '../../src/components/qr/qr-image';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MobileShellRoot, type MobileShellBridge, type MobileShellState } from '../../src/app/backend';
import {
  PAIRING_SCAN_COPY,
  defaultInstallationName,
  parsePairingLink,
} from '../../src/app/backend/mobile-pairing';
import type { QrCamera } from '../../src/components/qr';
import { contractExamples } from '../../src/dev/contract-mock';

vi.mock('../../src/components/qr/qr-image', () => ({ decodeQrImage: vi.fn() }));

const decodeImage = vi.mocked(decodeQrImage);
const scannerName = '扫描配对二维码';
const unpaired: MobileShellState = { status: 'unpaired', hosts: [] };

function openScanner() {
  fireEvent.click(screen.getByRole('button', { name: '扫码配对' }));
  return screen.getByRole('dialog', { name: scannerName });
}

function pickImage(dialog: HTMLElement, file: File) {
  fireEvent.change(dialog.querySelector('input[type="file"]')!, { target: { files: [file] } });
}

async function waitForReturn(marker: unknown) {
  await waitFor(() => expect(window.history.state).toEqual(marker));
  expect(screen.queryByRole('dialog', { name: scannerName })).toBeNull();
}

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

let originalHistory: { state: unknown; url: string };
beforeEach(() => {
  originalHistory = { state: window.history.state, url: location.href };
});

afterEach(async () => {
  vi.useRealTimers();
  try {
    cleanup();
    await waitFor(() => expect(window.history.state?.mobePairingScan).toBeUndefined());
  } finally {
    window.history.replaceState(originalHistory.state, '', originalHistory.url);
    vi.restoreAllMocks();
    decodeImage.mockReset();
  }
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
    vi.useRealTimers();
    await waitForReturn(null);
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
    expect(screen.getByRole('dialog', { name: scannerName })).toBeTruthy();
    expect(screen.getByRole('button', { name: '从相册选择' })).toBeTruthy();
    vi.useRealTimers();
    fireEvent.click(screen.getByRole('button', { name: '关闭相机' }));
    await waitForReturn(null);
  });

  it('opens once per gesture in StrictMode and returns from close, Escape and system Back', async () => {
    const stop = vi.fn();
    const camera = { available: () => true, start: vi.fn(async () => stop), readFrame: () => null };
    const { bridge } = bridgeFor(unpaired);
    const origin = { page: 'pairing' };
    window.history.replaceState({ page: 'previous' }, '', '#previous');
    window.history.pushState(origin, '', '#pairing');
    const initialLength = window.history.length;
    render(<StrictMode><MobileShellRoot bridge={bridge} camera={camera} renderConnected={() => null} /></StrictMode>);
    await screen.findByRole('button', { name: '扫码配对' });

    const closeActions = [
      () => fireEvent.click(screen.getByRole('button', { name: '关闭相机' })),
      () => fireEvent.keyDown(document, { key: 'Escape' }),
      () => window.history.back(),
    ];
    for (const [index, close] of closeActions.entries()) {
      expect(openScanner()).toHaveClass('qr-scanner');
      await screen.findByText('对准电脑上的配对二维码。');
      expect(camera.start).toHaveBeenCalledTimes(index + 1);
      expect(window.history.length).toBe(initialLength + 1);
      close();
      await waitForReturn(origin);
      expect(location.hash).toBe('#pairing');
      expect(stop).toHaveBeenCalledTimes(index + 1);
    }
  });

  it('pairs once from the camera, ignores late results and returns with the default name', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    vi.spyOn(Date, 'now').mockReturnValue(created.expiresAtMs - 1);
    const original = { page: 'pairing' };
    window.history.replaceState(original, '');
    const { bridge, importIntro, startPairing } = bridgeFor(unpaired);
    const stop = vi.fn();
    const readFrame = vi.fn(() => created.pairingLink);
    const camera = { available: () => true, start: async () => stop, readFrame };
    let finishPhoto!: (result: string) => void;
    const photo = new Promise<string>((resolve) => { finishPhoto = resolve; });
    decodeImage.mockReturnValueOnce(photo);
    render(<MobileShellRoot bridge={bridge} camera={camera} renderConnected={() => null} />);
    await screen.findByRole('button', { name: '扫码配对' });
    const deviceName = screen.getByLabelText('本机设备名称');
    const defaultName = deviceName.getAttribute('placeholder');
    fireEvent.change(deviceName, { target: { value: '' } });
    const dialog = openScanner();
    pickImage(dialog, new File(['picture'], 'pairing.png', { type: 'image/png' }));
    expect(decodeImage).toHaveBeenCalledTimes(1);
    await act(async () => {});
    await act(async () => { vi.advanceTimersByTime(250); });
    await act(async () => { finishPhoto(created.pairingLink); vi.advanceTimersByTime(1000); });
    await waitForReturn(original);
    expect(readFrame).toHaveBeenCalledTimes(1);
    expect(stop).toHaveBeenCalledTimes(1);
    expect(importIntro.mock.calls).toEqual([[created.introCode, null]]);
    expect(startPairing.mock.calls).toEqual([[created.targetHost, created.pairingCode, defaultName]]);
  });

  it('pairs once when a photo succeeds before the next camera frame', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    vi.spyOn(Date, 'now').mockReturnValue(created.expiresAtMs - 1);
    const { bridge, importIntro, startPairing } = bridgeFor(unpaired);
    const stop = vi.fn();
    const readFrame = vi.fn(() => created.pairingLink);
    const camera = { available: () => true, start: async () => stop, readFrame };
    decodeImage.mockResolvedValueOnce(created.pairingLink);
    render(<MobileShellRoot bridge={bridge} camera={camera} renderConnected={() => null} />);
    await screen.findByRole('button', { name: '扫码配对' });
    const dialog = openScanner();
    await screen.findByText('对准电脑上的配对二维码。');
    await act(async () => { pickImage(dialog, new File(['picture'], 'pairing.png')); });
    await act(async () => { vi.advanceTimersByTime(1000); });
    await waitForReturn(originalHistory.state);
    expect(readFrame).not.toHaveBeenCalled();
    expect(stop).toHaveBeenCalledTimes(1);
    expect(importIntro.mock.calls).toEqual([[created.introCode, null]]);
    expect(startPairing).toHaveBeenCalledTimes(1);
  });

  it('returns to the original entry when its parent unmounts while scanning', async () => {
    const origin = { page: 'pairing before unmount' };
    window.history.replaceState(origin, '', '#pairing');
    const { bridge } = bridgeFor(unpaired);
    const stop = vi.fn();
    const camera = { available: () => true, start: async () => stop, readFrame: () => null };
    const { unmount } = render(<MobileShellRoot bridge={bridge} camera={camera} renderConnected={() => null} />);
    await screen.findByRole('button', { name: '扫码配对' });
    openScanner();
    await screen.findByText('对准电脑上的配对二维码。');
    expect(window.history.state.mobePairingScan).toBeTruthy();
    unmount();
    await waitForReturn(origin);
    expect(location.hash).toBe('#pairing');
    expect(stop).toHaveBeenCalledTimes(1);
  });

  it('lets the user retry one photo across all failures and pair without camera permission', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(created.expiresAtMs);
    const { bridge, importIntro, startPairing } = bridgeFor(unpaired);
    const camera = { available: () => true, start: async () => { throw new DOMException('Denied', 'NotAllowedError'); }, readFrame: () => null };
    const file = new File(['picture'], 'pairing.png', { type: 'image/png' });
    decodeImage.mockResolvedValueOnce(null)
      .mockResolvedValueOnce('https://example.invalid/')
      .mockResolvedValueOnce(created.pairingLink)
      .mockRejectedValueOnce(new Error('Invalid image'))
      .mockResolvedValueOnce(created.pairingLink);
    render(<MobileShellRoot bridge={bridge} camera={camera} renderConnected={() => null} />);
    await screen.findByRole('button', { name: '扫码配对' });
    const dialog = openScanner();
    await screen.findByRole('heading', { name: '没有相机权限' });
    for (const message of ['图片里没找到二维码。请换一张清晰的图片。', PAIRING_SCAN_COPY.foreign,
      PAIRING_SCAN_COPY.expired, '无法打开这张图片。可以先截屏，再选截图。']) {
      pickImage(dialog, file);
      expect(await screen.findByText(message)).toHaveAttribute('role', 'alert');
      expect(dialog).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '从相册选择' })).toBeEnabled();
      expect(startPairing).not.toHaveBeenCalled();
    }
    now.mockReturnValue(created.expiresAtMs - 1);
    pickImage(dialog, file);
    await waitForReturn(null);
    expect(decodeImage.mock.calls).toEqual(Array.from({ length: 5 }, () => [file]));
    expect(importIntro).toHaveBeenCalledTimes(1);
    expect(startPairing).toHaveBeenCalledTimes(1);
  });

  it('uses the same default name for manual pairing when the device name is blank', async () => {
    const { bridge, startPairing } = bridgeFor(unpaired);
    render(<MobileShellRoot bridge={bridge} renderConnected={() => null} />);
    const deviceName = await screen.findByLabelText('本机设备名称');
    const defaultName = deviceName.getAttribute('placeholder');
    expect(defaultName).toBeTruthy();
    fireEvent.change(deviceName, { target: { value: '   ' } });
    fireEvent.click(screen.getByText('手动配对'));
    fireEvent.change(screen.getByLabelText('8 位配对短码或配对码 JSON'), { target: { value: '4821 3057' } });
    fireEvent.click(screen.getByRole('button', { name: '发起配对' }));
    await waitFor(() => expect(startPairing).toHaveBeenCalledWith(null, '4821 3057', defaultName));
  });
});

describe('opening the scanner again before the browser has returned', () => {
  function renderScan() {
    const { bridge } = bridgeFor(unpaired);
    const camera: QrCamera = { available: () => true, start: async () => () => {}, readFrame: () => null };
    const view = render(<MobileShellRoot bridge={bridge} camera={camera} pollIntervalMs={60_000} renderConnected={() => null} />);
    const goBack = window.history.back.bind(window.history);
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => {});
    const arrive = async () => {
      await act(async () => {
        const returned = new Promise((resolve) => { window.addEventListener('popstate', resolve, { once: true }); });
        goBack();
        await returned;
      });
    };
    return { ...view, back, arrive };
  }
  const close = () => { fireEvent.keyDown(screen.getByRole('dialog', { name: scannerName }), { key: 'Escape' }); };
  const scanner = () => screen.queryByRole('dialog', { name: scannerName });

  it('opens on the first tap, survives the late return and still closes on system Back', async () => {
    const origin = window.history.state;
    const { arrive } = renderScan();
    await screen.findByRole('button', { name: '扫码配对' });
    openScanner();
    close();
    expect(scanner()).toBeNull();
    openScanner();
    await arrive();
    expect(scanner()).not.toBeNull();
    expect(window.history.state?.mobePairingScan).toEqual(expect.any(String));
    await arrive();
    expect(scanner()).toBeNull();
    expect(window.history.state).toEqual(origin);
  });

  it('goes back once and stays closed when it is closed again before the return', async () => {
    const origin = window.history.state;
    const { arrive, back } = renderScan();
    await screen.findByRole('button', { name: '扫码配对' });
    openScanner();
    close();
    openScanner();
    close();
    expect(back).toHaveBeenCalledTimes(1);
    await arrive();
    expect(scanner()).toBeNull();
    expect(window.history.state).toEqual(origin);
  });

  it('keeps working when the return never arrives', async () => {
    const { back, arrive } = renderScan();
    await screen.findByRole('button', { name: '扫码配对' });
    for (let turn = 0; turn < 3; turn += 1) {
      openScanner();
      close();
      expect(scanner()).toBeNull();
    }
    expect(back).toHaveBeenCalledTimes(1);
    await arrive();
  });

  it('opens nothing and goes back once when the page is left before the return', async () => {
    const origin = window.history.state;
    const { arrive, back, unmount } = renderScan();
    await screen.findByRole('button', { name: '扫码配对' });
    openScanner();
    close();
    openScanner();
    unmount();
    expect(back).toHaveBeenCalledTimes(1);
    await arrive();
    expect(scanner()).toBeNull();
    expect(window.history.state).toEqual(origin);
  });
});

describe('adding a computer while another one is connected', () => {
  const office = { targetHost: `h.${'a'.repeat(26)}`, label: 'Office PC', port: 7448, active: true, paired: true };
  const added = { targetHost: created.targetHost, label: 'Home PC', port: 7449, active: false, paired: false };
  const connected = (hosts: MobileShellState['hosts']): MobileShellState => ({
    status: 'connected',
    targetHost: office.targetHost,
    hosts,
    descriptor: {
      interfaceVersion: 1,
      driver: 'daemon',
      phase: 'ready',
      generation: '1:1',
      catalogDigest: `sha256:${'a'.repeat(64)}`,
      ownerScope: 'u:owner',
      daemonVersion: '0.5.6',
      methods: [{ name: 'conversations.list', callable: true, state: 'available', mutates: false }],
      verifiedWrites: [],
    },
  });

  async function openAddComputer(readFrame: () => string | null = () => null) {
    const setup = bridgeFor(connected([office]));
    setup.bridge.invoke = (async () => {
      setup.set({
        status: 'disconnected', targetHost: office.targetHost, hosts: [office, added],
        error: { code: 'TARGET_UNREACHABLE', message: '当前会话已断开', dispatch: 'not-dispatched' },
      });
      throw { code: 'IPC_TIMEOUT', message: 'timed out', dispatch: 'unknown' };
    }) as MobileShellBridge['invoke'];
    setup.importIntro.mockImplementation(async () => {
      setup.set(connected([office, added]));
      return connected([office, added]);
    });
    const camera: QrCamera = { available: () => true, start: async () => () => {}, readFrame };
    render(
      <MobileShellRoot
        bridge={setup.bridge}
        pollIntervalMs={60_000}
        camera={camera}
        renderConnected={({ capabilities, connection }) => (
          <>
            <button type="button" onClick={() => capabilities.hostLink!.addComputer()}>添加电脑</button>
            <button type="button" onClick={() => { void connection.client.conversations.list({}).catch(() => {}); }}>模拟断线</button>
          </>
        )}
      />,
    );
    fireEvent.click(await screen.findByRole('button', { name: '添加电脑' }));
    await screen.findByText('配对并连接目标电脑');
    return setup;
  }

  async function scan() {
    openScanner();
    await screen.findByText('对准电脑上的配对二维码。');
    await act(async () => { vi.advanceTimersByTime(300); });
  }

  it('keeps the pairing page with the reason after a failure and pairs on the next scan', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    vi.spyOn(Date, 'now').mockReturnValue(created.expiresAtMs - 60_000);
    const { startPairing, set } = await openAddComputer(() => created.pairingLink);
    startPairing.mockRejectedValueOnce({ code: 'TARGET_UNREACHABLE', message: '连不上这台电脑', dispatch: 'not-dispatched' });
    await scan();
    expect(await screen.findByRole('alert')).toHaveTextContent('连不上这台电脑');
    expect(screen.getByText('配对并连接目标电脑')).toBeTruthy();

    startPairing.mockImplementationOnce(async () => {
      const next: MobileShellState = {
        status: 'pairing_pending', targetHost: created.targetHost, installationName: 'My Phone',
        expiresAtMs: created.expiresAtMs, daemonVersion: '0.5.6', hosts: [office, added],
      };
      set(next);
      return next;
    });
    await scan();
    await screen.findByText('等待目标电脑确认');
    expect(startPairing).toHaveBeenCalledTimes(2);
  });

  it('stays on the pairing page after a manual import so the code can be entered', async () => {
    const { startPairing } = await openAddComputer();
    startPairing.mockRejectedValueOnce({ code: 'PAIRING_REJECTED', message: '配对码不正确', dispatch: 'not-dispatched' });
    fireEvent.change(screen.getByLabelText('引介码 JSON'), { target: { value: created.introCode } });
    fireEvent.click(screen.getByText('导入引介码'));
    fireEvent.change(await screen.findByLabelText('选择配对目标电脑'), { target: { value: added.targetHost } });
    await waitFor(() => expect(screen.getByLabelText('选择配对目标电脑')).toHaveValue(added.targetHost));
    fireEvent.change(screen.getByLabelText('8 位配对短码或配对码 JSON'), { target: { value: '4821 3057' } });
    fireEvent.click(screen.getByText('发起配对'));
    expect(await screen.findByRole('alert')).toHaveTextContent('配对码不正确');
    expect(startPairing).toHaveBeenCalledWith(added.targetHost, '4821 3057', 'My Phone');
  });

  it('shows the update advice when the added computer speaks another protocol version', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    vi.spyOn(Date, 'now').mockReturnValue(created.expiresAtMs - 60_000);
    const { startPairing, set } = await openAddComputer(() => created.pairingLink);
    const error = {
      code: 'PROTOCOL_VERSION_UNSUPPORTED', message: '协议版本不兼容', dispatch: 'not-dispatched' as const,
      versionMismatch: { clientVersion: 1, daemonVersion: 2, upgradeSide: 'mobile' as const },
    };
    startPairing.mockImplementationOnce(async () => {
      set({ status: 'disconnected', targetHost: created.targetHost, hosts: [office, added], error });
      throw error;
    });
    await scan();
    expect(await screen.findByRole('heading', { name: '协议主版本不兼容' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '管理或配对电脑' }));
    expect(await screen.findByText('配对并连接目标电脑')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('shows why the connection ended when a pending pairing turns into a disconnect', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    vi.spyOn(Date, 'now').mockReturnValue(created.expiresAtMs - 60_000);
    const { startPairing, set } = await openAddComputer(() => created.pairingLink);
    startPairing.mockImplementationOnce(async () => {
      const next: MobileShellState = {
        status: 'pairing_pending', targetHost: created.targetHost, installationName: 'My Phone',
        expiresAtMs: created.expiresAtMs, daemonVersion: '0.5.6', hosts: [office, added],
      };
      set(next);
      return next;
    });
    await scan();
    await screen.findByText('等待目标电脑确认');
    set({
      status: 'disconnected', targetHost: created.targetHost, hosts: [office, added],
      error: { code: 'TARGET_UNREACHABLE', message: '电脑已离线', dispatch: 'not-dispatched' },
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(await screen.findByRole('heading', { name: '尚未连接到目标电脑' })).toBeTruthy();
    expect(screen.getByText('电脑已离线')).toBeTruthy();
  });

  it('keeps a failed status check visible while the pairing is still pending', async () => {
    const pending: MobileShellState = {
      status: 'pairing_pending', targetHost: created.targetHost, installationName: 'My Phone',
      expiresAtMs: created.expiresAtMs, daemonVersion: '0.5.6', hosts: [added],
    };
    const { bridge } = bridgeFor(pending);
    const shellState = vi.fn(async () => pending);
    bridge.shellState = shellState;
    bridge.pollPairing = async () => { throw { code: 'IPC_TIMEOUT', message: '检查超时', dispatch: 'unknown' }; };
    render(<MobileShellRoot bridge={bridge} pollIntervalMs={60_000} renderConnected={() => null} />);
    fireEvent.click(await screen.findByRole('button', { name: '立即检查状态' }));
    await waitFor(() => expect(shellState).toHaveBeenCalledTimes(2));
    await act(async () => {});
    expect(screen.getByRole('alert')).toHaveTextContent('检查超时');
  });

  it('does not carry an abandoned pairing failure into a later disconnect', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    vi.spyOn(Date, 'now').mockReturnValue(created.expiresAtMs - 60_000);
    const { startPairing } = await openAddComputer(() => created.pairingLink);
    startPairing.mockRejectedValueOnce({ code: 'TARGET_UNREACHABLE', message: '连不上这台电脑', dispatch: 'not-dispatched' });
    await scan();
    await screen.findByRole('alert');
    fireEvent.click(screen.getByRole('button', { name: '返回当前会话' }));
    fireEvent.click(await screen.findByRole('button', { name: '模拟断线' }));
    await screen.findByRole('heading', { name: '尚未连接到目标电脑' });
    expect(screen.getByText('当前会话已断开')).toBeTruthy();
    expect(screen.queryByText(/连不上这台电脑/)).toBeNull();
  });

  it('returns to the connected computer and opens without the previous reason next time', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    vi.spyOn(Date, 'now').mockReturnValue(created.expiresAtMs - 60_000);
    const { startPairing } = await openAddComputer(() => created.pairingLink);
    startPairing.mockRejectedValueOnce({ code: 'TARGET_UNREACHABLE', message: '连不上这台电脑', dispatch: 'not-dispatched' });
    await scan();
    await screen.findByRole('alert');
    fireEvent.click(screen.getByRole('button', { name: '返回当前会话' }));
    fireEvent.click(await screen.findByRole('button', { name: '添加电脑' }));
    await screen.findByText('配对并连接目标电脑');
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
