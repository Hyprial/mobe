import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { App } from '../../../src/App';
import { feedModule } from '../../../src/app/routes/feed';
import type { RouteContext } from '../../../src/app/routes/types';
import { connectContractMock, contractExamples } from '../../../src/dev/contract-mock';
import { createMobilePairingApi, type MobilePairingStatus } from '../../../src/features/settings';

const waiting = contractExamples('mobile.pair.status').find(example => example.name === 'phone-waiting')!.result as unknown as MobilePairingStatus;
const empty = { ...waiting, pending: null };

function request(id = '1'.repeat(32), lifetime = 60_000) {
  return { ...waiting, pending: { ...waiting.pending!, pairingId: id, expiresAtMs: Date.now() + lifetime } };
}

async function desktop(ordinary = false) {
  const { connection } = await connectContractMock({ scenario: 'success', cases: {
    'user.device.list': 'three-devices', 'notifications.list': ordinary ? 'three-kinds' : 'no-notifications',
    'notifications.seen': 'see-all',
  } });
  const { mobile, notifications } = connection.client;
  vi.spyOn(notifications, 'status').mockResolvedValue({ unseenCount: ordinary ? 2 : 0 });
  const seen = vi.spyOn(notifications, 'seen');
  const status = vi.spyOn(mobile.pair, 'status').mockResolvedValue(empty);
  const confirm = vi.spyOn(mobile.pair, 'confirm');
  const reject = vi.spyOn(mobile.pair, 'reject');
  const ctx = {
    capabilities: {}, authenticated: true, canCall: () => true,
    state: { sessionIdentity: 'desktop' }, ports: feedModule.createPorts!(connection),
  } as unknown as RouteContext;
  return { connection, ctx, status, confirm, reject, seen, api: createMobilePairingApi(connection)! };
}

function Badge({ ctx }: { ctx: RouteContext }) {
  return <output>{Number(feedModule.sidebar!.pairingUnread!(ctx))}</output>;
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('local pairing notices', () => {
  it('leaves ordinary notifications and their seen cursor intact while deduplicating each round', async () => {
    const { connection, status, seen, confirm, reject } = await desktop(true);
    status.mockResolvedValue(request());
    render(<App backend={{ status: 'connected', connection }} />);
    fireEvent.click(await screen.findByRole('button', { name: '通知，3 条未读' }));
    await screen.findByText('laptop has been offline since 09:12.');
    expect(screen.getAllByText('手机请求连接这台电脑')).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: '全部标为已读' }));
    await waitFor(() => expect(seen).toHaveBeenCalledExactlyOnceWith({ throughSeq: 3 }));
    fireEvent.click(await screen.findByRole('button', { name: '通知' }));
    await waitFor(() => expect(screen.queryByText('手机请求连接这台电脑')).toBeNull());
    await act(async () => { window.dispatchEvent(new Event('focus')); });
    expect(screen.getByRole('button', { name: '通知' })).toBeInTheDocument();
    status.mockResolvedValue(request('2'.repeat(32)));
    await act(async () => { window.dispatchEvent(new Event('focus')); });
    await screen.findByRole('button', { name: '通知，1 条未读' });
    expect(confirm).not.toHaveBeenCalled();
    expect(reject).not.toHaveBeenCalled();
    expect(seen).toHaveBeenCalledTimes(1);
  });

  it('preserves an ordinary list retry while the pairing notice is active', async () => {
    const { connection, status } = await desktop();
    status.mockResolvedValue(request());
    const list = vi.spyOn(connection.client.notifications, 'list').mockRejectedValueOnce(new Error('offline'));
    render(<App backend={{ status: 'connected', connection }} />);
    fireEvent.click(await screen.findByRole('button', { name: '通知，1 条未读' }));
    fireEvent.click(await screen.findByRole('button', { name: /重试/ }));
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
    expect(screen.getByText('手机请求连接这台电脑')).toBeInTheDocument();
  });

  it('ignores a late decision from the prior round, and removes a cleared or mismatched request', async () => {
    const { ctx, api, status, reject } = await desktop();
    const first = request();
    const second = request('2'.repeat(32));
    status.mockResolvedValue(first);
    const view = render(<Badge ctx={ctx} />);
    await waitFor(() => expect(view.container).toHaveTextContent('1'));
    let finish!: () => void;
    reject.mockReturnValueOnce(new Promise(resolve => {
      finish = () => resolve({ rejected: true, pairingId: first.pending.pairingId });
    }));
    const pending = api.reject!(first.pending.clientPublic!, first.pending.pairingId);
    status.mockResolvedValue(second);
    await act(async () => { await api.status(); });
    await act(async () => { finish(); await pending; });
    expect(view.container).toHaveTextContent('1');
    status.mockResolvedValue({ ...second, targetHost: 'unrelated-host' });
    await act(async () => { await api.status(); });
    expect(view.container).toHaveTextContent('0');
    status.mockResolvedValue(second);
    await act(async () => { await api.status(); });
    expect(view.container).toHaveTextContent('1');
    status.mockResolvedValue(empty);
    await act(async () => { await api.status(); });
    expect(view.container).toHaveTextContent('0');
  });

  it('opens the existing dialog from one private bell item and rereads before any decision', async () => {
    const { connection, status, confirm, reject, seen } = await desktop();
    const current = request();
    status.mockResolvedValue(current);
    render(<App backend={{ status: 'connected', connection }} />);
    const bell = await screen.findByRole('button', { name: '通知，1 条未读' });
    fireEvent.click(bell);
    const item = await screen.findByRole('button', { name: /手机请求连接这台电脑/ });
    expect(item.outerHTML).not.toContain(current.pending.clientPublic!);
    expect(item.outerHTML).not.toContain(current.pending.installationName!);
    expect(item.outerHTML).not.toContain(current.pending.pairingId);
    const before = status.mock.calls.length;
    fireEvent.click(item);
    const dialog = await screen.findByRole('dialog', { name: '允许手机连接？' });
    expect(status.mock.calls.length).toBeGreaterThan(before);
    fireEvent.click(within(dialog).getByRole('button', { name: '稍后决定' }));
    await screen.findByRole('button', { name: '查看' });
    expect(confirm).not.toHaveBeenCalled();
    expect(reject).not.toHaveBeenCalled();
    expect(seen).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '通知，1 条未读' })).toBeNull();
  });

  it('tracks an unclaimed code after closing the dialog and drops the request on expiry', async () => {
    const { ctx, api, status, connection } = await desktop();
    vi.useFakeTimers();
    const view = render(<Badge ctx={ctx} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
    expect(status).toHaveBeenCalledTimes(1);
    const next = request('2'.repeat(32), 6500);
    const created = await connection.client.mobile.pair.create({});
    vi.spyOn(connection.client.mobile.pair, 'create').mockResolvedValue({
      ...created, pairingId: next.pending.pairingId, expiresAtMs: next.pending.expiresAtMs,
    });
    status.mockResolvedValue({ ...next, pending: { ...next.pending, clientPublic: null, installationName: null } });
    await act(async () => { await api.create(); });
    expect(view.container).toHaveTextContent('0');
    status.mockResolvedValue(next);
    await act(async () => { await vi.advanceTimersByTimeAsync(4500); });
    expect(view.container).toHaveTextContent('1');
    status.mockRejectedValue(new Error('offline'));
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    expect(view.container).toHaveTextContent('0');
    const expired = status.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(6500); });
    expect(status).toHaveBeenCalledTimes(expired);
  });

  it('isolates clients, refuses phone and old snapshots, and ignores late reads after logout', async () => {
    const first = await desktop();
    const other = await desktop();
    const current = request();
    first.status.mockResolvedValue(current);
    other.status.mockResolvedValue({ ...current, pending: { ...current.pending, pairingId: undefined } });
    const phone = { ...first.ctx, capabilities: { hostLink: {} } } as RouteContext;
    const view = render(<Badge ctx={phone} />);
    expect(first.status).not.toHaveBeenCalled();
    view.rerender(<Badge ctx={first.ctx} />);
    await waitFor(() => expect(view.container).toHaveTextContent('1'));
    const second = render(<Badge ctx={other.ctx} />);
    await waitFor(() => expect(other.status).toHaveBeenCalled());
    expect(second.container).toHaveTextContent('0');
    let finish!: (snapshot: MobilePairingStatus) => void;
    first.status.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    fireEvent.focus(window);
    view.rerender(<Badge ctx={{ ...first.ctx, authenticated: false }} />);
    expect(view.container).toHaveTextContent('0');
    first.status.mockResolvedValue(empty);
    view.rerender(<Badge ctx={{ ...first.ctx, state: { ...first.ctx.state, sessionIdentity: 'other' } }} />);
    await act(async () => { finish(current); });
    expect(view.container).toHaveTextContent('0');
  });
});
