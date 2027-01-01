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

type Created = { generation: number; targetHost: string; pairingCode: string; pairingId?: string; pairingLink: string; shortCode: string; expiresAtMs: number; introCode: string };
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
    const unclaimed: MobilePairingStatus = { ...empty, pending: {
      ...waiting.pending!, pairingId: created.pairingId, clientPublic: null, requestId: null, expiresAtMs: created.expiresAtMs,
    } };
    const api: MobilePairingApi = { ...base, status: vi.fn(async () => unclaimed).mockResolvedValueOnce(empty) };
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
    renderWithNotifications(<MobilePairingDialog open api={api} onClose={vi.fn()} identity={<p>电脑「工作台」 · 账号「测试账号」</p>}
      now={() => waiting.pending!.expiresAtMs - 120_000} />);
    const prompt = await screen.findByRole('dialog', { name: '允许手机连接？' });
    expect(prompt.textContent).toContain('允许「Pixel 8」连接这台电脑？');
    expect(prompt.textContent).toContain('2:00 后过期');
    expect(prompt.textContent).toContain('电脑「工作台」 · 账号「测试账号」');
    expect(prompt.textContent).not.toContain('nodekey:');
    fireEvent.click(within(prompt).getByRole('button', { name: '允许' }));
    await waitFor(() => expect(confirm).toHaveBeenCalledWith(waiting.pending!.clientPublic, waiting.pending!.pairingId));
  });

  it('keeps a way back after 稍后决定 and lists the paired phone with 撤销', async () => {
    const base = await mockApi();
    const revoke = vi.fn(base.revoke!);
    const api: MobilePairingApi = { ...base, revoke, status: async () => ({
      ...waiting, pending: { ...waiting.pending!, expiresAtMs: Date.now() + 60_000 },
    }) };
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

describe('电脑核对本轮手机申请', () => {
  const first = '1'.repeat(32);
  const second = '2'.repeat(32);
  const phone = (pairingId: string): MobilePairingStatus => ({
    ...waiting, pending: { ...waiting.pending!, pairingId, expiresAtMs: Date.now() + 120_000 },
  });
  const dialog = () => screen.findByRole('dialog', { name: '允许手机连接？' });

  it('uses the generated reject method with the displayed phone and pairingId', async () => {
    const mock = await connectContractMock({ scenario: 'success' });
    const { client, methodAccess } = mock.connection;
    const api = createMobilePairingApi({ client, methodAccess })!;
    const reject = vi.spyOn(client.mobile.pair, 'reject');
    const clientPublic = waiting.pending!.clientPublic!;
    await expect(api.reject!(clientPublic, first)).resolves.toEqual({ rejected: true, pairingId: first });
    expect(reject).toHaveBeenCalledExactlyOnceWith({ clientPublic, pairingId: first });
    reject.mockResolvedValueOnce({ rejected: true, pairingId: first });
    await expect(api.reject!(clientPublic, second)).rejects.toMatchObject({ code: 'MOBILE_PAIRING_RESULT_INVALID' });
  });

  it('retires the old allow button before the same phone claims another code', async () => {
    const base = await mockApi();
    const status = vi.fn(async () => phone(second)).mockResolvedValueOnce(phone(first));
    const confirm = vi.fn(base.confirm!);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    renderWithNotifications(<MobilePairingDialog open api={{ ...base, status, confirm }} onClose={vi.fn()} />);
    const oldButton = within(await dialog()).getByRole('button', { name: '允许' });
    oldButton.focus();
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(oldButton.isConnected).toBe(false);
    fireEvent.click(oldButton);
    expect(confirm).not.toHaveBeenCalled();
    fireEvent.click(within(await dialog()).getByRole('button', { name: '允许' }));
    await waitFor(() => expect(confirm).toHaveBeenCalledExactlyOnceWith(waiting.pending!.clientPublic, second));
  });

  it('hides an invalidated code when another window finishes the request', async () => {
    const base = await mockApi();
    const session = { ...created, pairingId: first, expiresAtMs: Date.now() + 120_000 };
    const unclaimed = { ...empty, pending: { ...phone(first).pending!, clientPublic: null, requestId: null } };
    const status = vi.fn(async () => empty).mockResolvedValueOnce(empty).mockResolvedValueOnce(unclaimed);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    renderWithNotifications(<MobilePairingDialog open api={{ ...base, status, create: async () => session }} onClose={vi.fn()} />);
    await screen.findByText('还没有配对的手机。');
    fireEvent.click(screen.getByRole('button', { name: '配对手机' }));
    await screen.findByRole('img', { name: '配对二维码' });
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(screen.queryByRole('img', { name: '配对二维码' })).toBeNull();
  });

  it('stops offering a decision on an expired request even if a stale status still shows it', async () => {
    const base = await mockApi();
    const status = vi.fn(async () => ({ ...waiting, pending: { ...waiting.pending!, pairingId: first, expiresAtMs: Date.now() - 1 } }));
    renderWithNotifications(<MobilePairingDialog open api={{ ...base, status }} onClose={vi.fn()} />);
    await screen.findByText('iPhone 15');
    expect(screen.queryByRole('button', { name: '允许' })).toBeNull();
    expect(screen.queryByRole('button', { name: '拒绝' })).toBeNull();
  });

  it('never treats a malformed pairingId as a legacy request', async () => {
    const base = await mockApi();
    renderWithNotifications(<MobilePairingDialog open api={{ ...base, status: async () => phone('bad') }} onClose={vi.fn()} />);
    await screen.findByText('iPhone 15');
    expect(screen.queryByRole('button', { name: '允许' })).toBeNull();
    expect(screen.queryByRole('button', { name: '拒绝' })).toBeNull();
  });

  it('rejects the displayed request once, retires the code and offers a new one', async () => {
    const base = await mockApi();
    const status = vi.fn(async () => empty).mockResolvedValueOnce(phone(first));
    const reject = vi.fn(async () => ({ rejected: true as const, pairingId: first }));
    const confirm = vi.fn(base.confirm!);
    const api: MobilePairingApi = { ...base, status, reject, confirm };
    renderWithNotifications(<MobilePairingDialog open api={api} onClose={vi.fn()} />);
    fireEvent.click(within(await dialog()).getByRole('button', { name: '拒绝' }));
    await screen.findByText(/已拒绝「Pixel 8」/);
    expect(reject).toHaveBeenCalledExactlyOnceWith(waiting.pending!.clientPublic, first);
    expect(confirm).not.toHaveBeenCalled();
    expect(screen.queryByRole('img', { name: '配对二维码' })).toBeNull();
    expect(screen.getByRole('button', { name: '重新生成' })).toBeTruthy();
  });

  it('asks again on a fresh code for the same phone and pins approval to that round', async () => {
    const base = await mockApi();
    const status = vi.fn(async () => phone(second)).mockResolvedValueOnce(phone(first));
    const confirm = vi.fn(base.confirm!);
    const api = { ...base, status, confirm };
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    renderWithNotifications(<MobilePairingDialog open api={api} onClose={vi.fn()} />);
    fireEvent.click(within(await dialog()).getByRole('button', { name: '稍后决定' }));
    expect(confirm).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog', { name: '允许手机连接？' })).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    fireEvent.click(within(await dialog()).getByRole('button', { name: '允许' }));
    await waitFor(() => expect(confirm).toHaveBeenCalledExactlyOnceWith(waiting.pending!.clientPublic, second));
  });

  it('does not restore a dismissed request from a late read after rejection', async () => {
    const base = await mockApi();
    let resolve!: (value: MobilePairingStatus) => void;
    const status = vi.fn(async () => empty).mockResolvedValueOnce(phone(first))
      .mockReturnValueOnce(new Promise<MobilePairingStatus>(done => { resolve = done; }));
    const reject = vi.fn(async () => ({ rejected: true as const, pairingId: first }));
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    renderWithNotifications(<MobilePairingDialog open api={{ ...base, status, reject }} onClose={vi.fn()} />);
    const prompt = await dialog();
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    fireEvent.click(within(prompt).getByRole('button', { name: '拒绝' }));
    await screen.findByText(/已拒绝/);
    await act(async () => { resolve(phone(first)); });
    expect(screen.queryByRole('dialog', { name: '允许手机连接？' })).toBeNull();
  });

  it('reports unknown outcomes, rereads and never resends the decision', async () => {
    const base = await mockApi();
    const status = vi.fn(async () => empty).mockResolvedValueOnce(phone(first));
    const reject = vi.fn(async () => { throw new MobilePairingError('TIMEOUT', 'unknown', 'mobile.pair.reject'); });
    renderWithNotifications(<MobilePairingDialog open api={{ ...base, status, reject }} onClose={vi.fn()} />);
    fireEvent.click(within(await dialog()).getByRole('button', { name: '拒绝' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('结果未知');
    expect(screen.queryByText(/已拒绝/)).toBeNull();
    expect(status).toHaveBeenCalledTimes(2);
    expect(reject).toHaveBeenCalledTimes(1);
  });

  it('keeps legacy confirmation without inventing a rejection', async () => {
    const base = await mockApi();
    const confirm = vi.fn(base.confirm!);
    const legacy = { ...waiting, pending: { ...waiting.pending!, pairingId: undefined, expiresAtMs: Date.now() + 60_000 } };
    const api = { ...base, confirm, status: vi.fn(async () => legacy) };
    renderWithNotifications(<MobilePairingDialog open api={api} onClose={vi.fn()} />);
    const prompt = await dialog();
    expect(within(prompt).queryByRole('button', { name: '拒绝' })).toBeNull();
    expect(within(prompt).getByText('选择「稍后决定」只会收起提示，配对请求仍在等待确认。')).toBeVisible();
    fireEvent.click(within(prompt).getByRole('button', { name: '允许' }));
    await waitFor(() => expect(confirm).toHaveBeenCalledExactlyOnceWith(waiting.pending!.clientPublic));
  });
});
