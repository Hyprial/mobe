/**
 * Decision record (#1896, 2026-12-23):
 * - Covers `ReviewApplications` recovery from transient auto-refresh failures: keeping the last known
 *   application rows with a rechecking notice, disabling approve/revoke buttons during recheck, retrying
 *   with strictly increasing backoff up to a bounded limit before showing the failure alert, re-reading
 *   the list without resending approve/revoke when a mutation receipt is lost, and cancelling timers plus
 *   ignoring late responses on unmount or group change.
 * - Uses fake timers and hand-written `Review` ports in jsdom.
 */
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ReviewApplications, type Review } from '../../../src/features/chat/impl/admission/Admission';

const ROOT_A = 'g.aaaaaaaaaaaaaaaaaaaaaaaaaa';
const ROOT_B = 'g.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const RECIPIENT = 'agent:alice:node:a.cccccccccccccccccccccccccc';

interface Row {
  readonly request: string;
  readonly applicant: string;
  readonly recipient: string;
  readonly title: string;
  readonly state: 'pending' | 'approved' | 'expired' | 'revoked' | 'consumed';
  readonly expiresAt: number;
}

function makeRow(state: Row['state'], overrides: Partial<Row> = {}): Row {
  return {
    request: 'a'.repeat(32),
    applicant: 'user:bob',
    recipient: RECIPIENT,
    title: 'support',
    state,
    expiresAt: state === 'approved' ? Date.now() + 60_000 : 0,
    ...overrides,
  };
}

function makeReview(send: Review['send'], refresh = vi.fn()): { readonly review: Review; readonly refresh: ReturnType<typeof vi.fn> } {
  return {
    refresh,
    review: {
      send,
      refresh,
      label: () => 'worker',
    },
  };
}

async function flushMicrotasks() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe('ReviewApplications resilience and lifecycle', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('recovers after an auto-refresh failure, disables actions while rechecking, and refreshes members on consumed', async () => {
    vi.useFakeTimers();
    const pendingRow = makeRow('pending');
    const otherPendingRow = makeRow('pending', { request: 'b'.repeat(32), applicant: 'user:carol' });
    const approvedRow = makeRow('approved');
    const consumedRow = makeRow('consumed');
    const send = vi.fn<Review['send']>()
      .mockResolvedValueOnce({ ok: true, items: [pendingRow, otherPendingRow] })
      .mockResolvedValueOnce({ ok: true, items: [approvedRow] })
      .mockResolvedValueOnce({ ok: true, items: [approvedRow, otherPendingRow] })
      .mockRejectedValueOnce(new Error('CALLER_NOT_AUTHORIZED'))
      .mockResolvedValueOnce({ ok: true, items: [consumedRow, otherPendingRow] });
    const { review, refresh } = makeReview(send);

    render(<ReviewApplications root={ROOT_A} review={review} />);
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '审批入群申请' }));
    });
    expect(screen.getAllByText('待预批')).toHaveLength(2);

    await act(async () => {
      fireEvent.click(screen.getAllByRole('button', { name: '预批一次（60 秒）' })[0]);
    });
    expect(screen.getByText('已预批，等待接待 Agent 加人')).toBeInTheDocument();
    expect(refresh).not.toHaveBeenCalled();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3_000);
    });
    expect(screen.getByText('已预批，等待接待 Agent 加人')).toBeInTheDocument();
    expect(screen.getByText(/正在重新核对/)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
    for (const button of screen.getAllByRole('button', { name: /预批一次|撤销/ })) {
      expect(button).toBeDisabled();
    }

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3_500);
    });
    expect(send).toHaveBeenCalledTimes(4);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(send).toHaveBeenCalledTimes(5);
    expect(screen.getByText('已入群')).toBeInTheDocument();
    expect(screen.queryByText(/正在重新核对/)).toBeNull();
    expect(refresh).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(send).toHaveBeenCalledTimes(5);
  });

  it('backs off with increasing intervals across consecutive failures and stops with the failure alert at the limit', async () => {
    vi.useFakeTimers();
    const pendingRow = makeRow('pending');
    const approvedRow = makeRow('approved');
    let listCalls = 0;
    let pollFailures = 0;
    const send = vi.fn<Review['send']>(async (params) => {
      if (params.action === 'approve') return { ok: true, items: [approvedRow] };
      listCalls += 1;
      if (listCalls === 1) return { ok: true, items: [pendingRow] };
      if (listCalls === 2) return { ok: true, items: [approvedRow] };
      pollFailures += 1;
      throw new Error('CALLER_NOT_AUTHORIZED');
    });
    const { review, refresh } = makeReview(send);

    render(<ReviewApplications root={ROOT_A} review={review} />);
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '审批入群申请' }));
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '预批一次（60 秒）' }));
    });
    expect(screen.getByText('已预批，等待接待 Agent 加人')).toBeInTheDocument();

    const failTimes: number[] = [];
    let previous = pollFailures;
    for (let step = 0; step < 60; step += 1) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1_000);
      });
      if (pollFailures > previous) {
        failTimes.push(Date.now());
        previous = pollFailures;
      }
    }

    expect(pollFailures).toBe(4);
    const gaps = failTimes.slice(1).map((time, index) => time - failTimes[index]);
    expect(gaps).toHaveLength(3);
    expect(gaps[0]).toBeGreaterThan(3_000);
    expect(gaps[1]).toBeGreaterThan(gaps[0]);
    expect(gaps[2]).toBeGreaterThan(gaps[1]);

    expect(screen.getByRole('alert')).toHaveTextContent('暂时无法确认审批状态。请刷新申请后再操作。');
    expect(screen.getByRole('button', { name: '刷新申请' })).toBeEnabled();
    expect(refresh).not.toHaveBeenCalled();

    const countAtStop = send.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(120_000);
    });
    expect(send).toHaveBeenCalledTimes(countAtStop);
  });

  it('re-reads list without resending approve or revoke when the mutation receipt is lost', async () => {
    vi.useFakeTimers();
    const pendingRow = makeRow('pending');
    const approvedRow = makeRow('approved');
    const revokedRow = makeRow('revoked');
    const send = vi.fn<Review['send']>()
      .mockResolvedValueOnce({ ok: true, items: [pendingRow] })
      .mockRejectedValueOnce(new Error('transport dropped'))
      .mockResolvedValueOnce({ ok: true, items: [approvedRow] })
      .mockRejectedValueOnce(new Error('transport dropped'))
      .mockResolvedValueOnce({ ok: true, items: [revokedRow] });
    const { review } = makeReview(send);

    render(<ReviewApplications root={ROOT_A} review={review} />);
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '审批入群申请' }));
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '预批一次（60 秒）' }));
    });

    expect(send.mock.calls.map(([params]) => params.action)).toEqual(['list', 'approve', 'list']);
    expect(screen.getByText('已预批，等待接待 Agent 加人')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '撤销' }));
    });
    expect(send.mock.calls.map(([params]) => params.action)).toEqual(['list', 'approve', 'list', 'revoke', 'list']);
    expect(screen.getByText('已撤销')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('reports an unconfirmed receipt without resending when approve fails and list still shows pending', async () => {
    vi.useFakeTimers();
    const pendingRow = makeRow('pending');
    const send = vi.fn<Review['send']>()
      .mockResolvedValueOnce({ ok: true, items: [pendingRow] })
      .mockRejectedValueOnce(new Error('transport dropped'))
      .mockResolvedValueOnce({ ok: true, items: [pendingRow] });
    const { review } = makeReview(send);

    render(<ReviewApplications root={ROOT_A} review={review} />);
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '审批入群申请' }));
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '预批一次（60 秒）' }));
    });

    expect(send.mock.calls.map(([params]) => params.action)).toEqual(['list', 'approve', 'list']);
    expect(screen.getByText('待预批')).toBeInTheDocument();
    expect(screen.getByText(/上次操作未收到回执/)).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15_000);
    });
    expect(send).toHaveBeenCalledTimes(3);
  });

  it('cancels timers and ignores late responses after unmount or switching root', async () => {
    vi.useFakeTimers();
    const approvedRow = makeRow('approved');
    const consumedRow = makeRow('consumed');
    let resolveInFlight!: (value: { ok: true; items: Row[] }) => void;
    const send = vi.fn<Review['send']>()
      .mockResolvedValueOnce({ ok: true, items: [approvedRow] })
      .mockImplementationOnce(() => new Promise(resolve => { resolveInFlight = resolve; }));
    const { review, refresh } = makeReview(send);

    const view = render(<ReviewApplications key={ROOT_A} root={ROOT_A} review={review} />);
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '审批入群申请' }));
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3_000);
    });
    expect(send).toHaveBeenCalledTimes(2);

    view.rerender(<ReviewApplications key={ROOT_B} root={ROOT_B} review={review} />);
    resolveInFlight({ ok: true, items: [consumedRow] });
    await flushMicrotasks();

    expect(refresh).not.toHaveBeenCalled();
    expect(screen.queryByText('已入群')).toBeNull();
    expect(screen.getByRole('button', { name: '审批入群申请' })).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(send).toHaveBeenCalledTimes(2);

    const send2 = vi.fn<Review['send']>().mockResolvedValue({ ok: true, items: [approvedRow] });
    const { review: review2, refresh: refresh2 } = makeReview(send2);
    view.rerender(<ReviewApplications key={ROOT_B} root={ROOT_B} review={review2} />);
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '审批入群申请' }));
    });
    view.unmount();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(send2).toHaveBeenCalledTimes(1);
    expect(refresh2).not.toHaveBeenCalled();
  });
});
