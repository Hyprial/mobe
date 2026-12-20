/**
 * Decision record (#1478 phone pairing on the PC GUI, 2026-12-20):
 * - Runs the dialog against Contract Mock (examples from contract/daemon-request/openapi.json) through the real
 *   generated client, so the request path is the production one. The mock answers every status read with the same
 *   example, so write follow-ups are checked by spying on the adapter.
 * - Covers: entry only on the current device with the port present, create → QR + grouped short code + countdown →
 *   expiry with 重新生成, the automatic 允许 prompt calling confirm with the pending clientPublic, 稍后决定 keeping a
 *   way back, revoke after a confirmation, and daemon refusals in words.
 */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { connectContractMock, contractExamples } from '../../../src/dev/contract-mock';
import {
  DevicePageView,
  MobilePairingDialog,
  MobilePairingError,
  createMobilePairingApi,
  type DevicePageActions,
  type DevicePageViewModel,
  type MobilePairingApi,
  type MobilePairingStatus,
} from '../../../src/features/settings';
import { renderWithNotifications } from '../../support/notify-harness';

type Created = { pairingLink: string; shortCode: string; expiresAtMs: number; introCode: string };
const created = contractExamples('mobile.pair.create').find((e) => e.name === 'created')!.result as unknown as Created;
const waiting = contractExamples('mobile.pair.status').find((e) => e.name === 'phone-waiting')!.result as unknown as MobilePairingStatus;
const empty = contractExamples('mobile.pair.status').find((e) => e.name === 'no-phones')!.result as unknown as MobilePairingStatus;

function deviceModel(scope: 'current' | 'remote'): DevicePageViewModel {
  return {
    status: 'ready', scope, title: '本机', presence: 'online', presenceText: null, offlineBanner: null,
    daemon: null, facts: [], agents: null, sections: [], restart: null,
  };
}

const stubActions: DevicePageActions = {
  onRefresh: vi.fn(), onRetryDevices: vi.fn(), onBackToDevices: vi.fn(), onOpenSection: vi.fn(),
  onOpenAgent: vi.fn(), onCancelRestart: vi.fn(),
};

async function mockApi(cases: Record<string, string> = {}): Promise<MobilePairingApi> {
  const mock = await connectContractMock({ scenario: 'success', cases });
  return createMobilePairingApi({ client: mock.connection.client, methodAccess: mock.connection.methodAccess })!;
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('连接手机 entry', () => {
  it('appears only on the current device when the pairing methods are admitted', async () => {
    const api = await mockApi();
    const { unmount } = renderWithNotifications(<DevicePageView model={deviceModel('current')} actions={stubActions} mobilePairing={api} />);
    fireEvent.click(screen.getByText('连接手机'));
    expect(await screen.findByRole('dialog', { name: /连接手机|允许手机连接/ })).toBeTruthy();
    unmount();
    renderWithNotifications(<DevicePageView model={deviceModel('remote')} actions={stubActions} mobilePairing={api} />);
    expect(screen.queryByText('连接手机')).toBeNull();
  });

  it('is absent when the catalog refuses mobile.pair.status', async () => {
    const mock = await connectContractMock({ scenario: 'success' });
    const refused = createMobilePairingApi({
      client: mock.connection.client,
      methodAccess: (method) => (method === 'mobile.pair.status' ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true }),
    });
    expect(refused).toBeUndefined();
  });
});

describe('MobilePairingDialog', () => {
  it('shows the QR, the grouped short code and a countdown, then offers 重新生成 after expiry', async () => {
    const base = await mockApi();
    let nowMs = created.expiresAtMs - 300_000;
    const api: MobilePairingApi = { ...base, status: vi.fn(async () => empty) };
    renderWithNotifications(<MobilePairingDialog open api={api} onClose={vi.fn()} now={() => nowMs} />);
    const dialog = await screen.findByRole('dialog', { name: '连接手机' });
    await waitFor(() => expect(within(dialog).getByText('还没有配对的手机。')).toBeTruthy());
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    fireEvent.click(within(dialog).getByRole('button', { name: '配对手机' }));
    await waitFor(() => expect(within(dialog).getByRole('img', { name: '配对二维码' })).toBeTruthy());
    expect(within(dialog).getByText('4821 3057')).toBeTruthy();
    expect(within(dialog).getByRole('timer').textContent).toBe('剩余 5:00');
    expect((within(dialog).getByLabelText('引介码') as HTMLTextAreaElement).value).toBe(created.introCode);
    const outsideManual = [...dialog.querySelectorAll('*')].filter((node) => !node.closest('details') && node.children.length === 0);
    expect(outsideManual.map((node) => node.textContent).join(' ')).not.toContain('nodekey:');
    nowMs = created.expiresAtMs - 61_000;
    await act(async () => { vi.advanceTimersByTime(1000); });
    expect(within(dialog).getByRole('timer').textContent).toBe('剩余 1:01');
    nowMs = created.expiresAtMs + 1;
    await act(async () => { vi.advanceTimersByTime(1000); });
    expect(within(dialog).getByRole('img', { name: '已过期的配对二维码' })).toBeTruthy();
    expect(within(dialog).getByRole('button', { name: '重新生成' })).toBeTruthy();
  });

  it('turns into 允许手机连接 when a phone waits and confirms with its clientPublic', async () => {
    const base = await mockApi();
    const confirm = vi.fn(base.confirm!);
    const api: MobilePairingApi = { ...base, confirm };
    renderWithNotifications(<MobilePairingDialog open api={api} onClose={vi.fn()} now={() => waiting.pending!.expiresAtMs - 120_000} />);
    const prompt = await screen.findByRole('dialog', { name: '允许手机连接？' });
    expect(prompt.textContent).toContain('允许「Pixel 8」连接这台电脑？');
    expect(prompt.textContent).toContain('2:00 后过期');
    expect(prompt.textContent).not.toContain('nodekey:');
    fireEvent.click(within(prompt).getByRole('button', { name: '允许' }));
    await waitFor(() => expect(confirm).toHaveBeenCalledWith(waiting.pending!.clientPublic));
  });

  it('keeps a way back after 稍后决定 and lists the paired phone with 撤销', async () => {
    const base = await mockApi();
    const revoke = vi.fn(base.revoke!);
    const api: MobilePairingApi = { ...base, revoke };
    renderWithNotifications(<MobilePairingDialog open api={api} onClose={vi.fn()} />);
    const prompt = await screen.findByRole('dialog', { name: '允许手机连接？' });
    fireEvent.click(within(prompt).getByRole('button', { name: '稍后决定' }));
    const dialog = await screen.findByRole('dialog', { name: '连接手机' });
    expect(within(dialog).getByText('「Pixel 8」正在请求连接这台电脑')).toBeTruthy();
    expect(within(dialog).getByText('iPhone 15')).toBeTruthy();
    fireEvent.click(within(dialog).getByRole('button', { name: '撤销' }));
    const ask = await screen.findByRole('dialog', { name: '撤销手机' });
    expect(ask.textContent).toContain('「iPhone 15」立即不能再连接这台电脑');
    fireEvent.click(within(ask).getByRole('button', { name: '撤销' }));
    await waitFor(() => expect(revoke).toHaveBeenCalledWith('mb_example_1'));
    fireEvent.click(within(await screen.findByRole('dialog', { name: '连接手机' })).getByRole('button', { name: '查看' }));
    expect(await screen.findByRole('dialog', { name: '允许手机连接？' })).toBeTruthy();
  });

  it('explains a forwarding refusal instead of drawing a code', async () => {
    const base = await mockApi();
    const api: MobilePairingApi = {
      ...base,
      status: vi.fn(async () => empty),
      create: vi.fn(async () => { throw new MobilePairingError('FORWARDING_UNAVAILABLE', 'not-dispatched', 'mobile.pair.create'); }),
    };
    renderWithNotifications(<MobilePairingDialog open api={api} onClose={vi.fn()} />);
    const dialog = await screen.findByRole('dialog', { name: '连接手机' });
    fireEvent.click(within(dialog).getByRole('button', { name: '配对手机' }));
    expect((await within(dialog).findByRole('alert')).textContent).toContain('转发服务还没就绪');
    expect(within(dialog).queryByRole('img')).toBeNull();
  });

  it('maps the Contract Mock domain error through the real client', async () => {
    const mock = await connectContractMock({ scenario: 'error', cases: { 'mobile.pair.create': 'forwarding-unavailable' } });
    const api = createMobilePairingApi({ client: mock.connection.client, methodAccess: mock.connection.methodAccess })!;
    await expect(api.create()).rejects.toMatchObject({ code: 'FORWARDING_UNAVAILABLE' });
  });
});
