import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import {
  harnessRoute, harnessShell, mountOrgShell, notServed, orgList, orgPortDouble, refreshOrgList,
  renderOrgShell, sidebar,
} from '../../support/org/shell-harness';

const listed = () => orgList([{ org: 'group-one' }, { org: 'group-two', current: true }]);
const entry = () => within(sidebar()).getByRole('button', { name: '加入 / 创建组织' });
const current = () => within(sidebar()).findByRole('button', { name: '当前组织，点击切换' });
const dialog = () => screen.queryByRole('dialog', { name: '加入或创建组织' });

function membership() {
  let read: () => unknown = () => orgList([]);
  const port = orgPortDouble((method) => {
    if (method === 'org.list') return read();
    if (method === 'targets') return { targets: [] };
    return notServed(method);
  });
  return {
    port,
    respond: (next: typeof read) => { read = next; },
    reads: () => port.calls.filter(c => c.method === 'org.list').length,
  };
}

describe('external membership changes', () => {
  it('checks once on returning to chat even after the five scheduled checks', async () => {
    const m = membership();
    vi.useFakeTimers();
    try {
      await act(async () => { mountOrgShell(m.port); });
      expect(entry()).toBeInTheDocument();
      await act(async () => { await vi.advanceTimersByTimeAsync(81_000); });
      expect(m.reads()).toBe(6);
      m.respond(listed);
      await act(async () => harnessShell().backToChat());
      expect(m.reads()).toBe(7);
      expect(within(sidebar()).getByRole('button', { name: '当前组织，点击切换' })).toHaveTextContent('two');
      await act(async () => { await vi.advanceTimersByTimeAsync(100_000); });
      expect(m.reads()).toBe(7);
    } finally {
      vi.useRealTimers();
    }
  });

  it('opens the original form only after confirming an empty list', async () => {
    const m = membership();
    await renderOrgShell(m.port);
    await waitFor(entry);
    fireEvent.click(entry());
    expect(dialog()).toBeNull();
    await waitFor(() => expect(dialog()).toBeInTheDocument());
    expect(m.reads()).toBe(2);
    expect(m.port.calls.filter(c => ['org.create', 'org.join', 'org.use'].includes(c.method))).toEqual([]);
  });

  it('checks a stale entry without a focus event before offering to join', async () => {
    const m = membership();
    await renderOrgShell(m.port);
    await waitFor(entry);
    m.respond(listed);
    fireEvent.click(entry());
    expect(await current()).toHaveTextContent('two');
    expect(await screen.findByRole('button', { name: '组织名册 · two' })).toBeInTheDocument();
    expect(dialog()).toBeNull();
    expect(m.reads()).toBe(2);
  });

  it('shares a focus check and opens the listed current organisation and its roster', async () => {
    const m = membership();
    await renderOrgShell(m.port);
    await waitFor(entry);
    const trigger = entry();
    let finish!: (value: unknown) => void;
    m.respond(() => new Promise(resolve => { finish = resolve; }));
    fireEvent.focus(window);
    fireEvent.click(trigger);
    fireEvent.click(trigger);
    expect(dialog()).toBeNull();
    expect(screen.getByRole('status', { name: '正在读取组织' })).toBeInTheDocument();
    await act(async () => finish(listed()));
    expect(m.reads()).toBe(2);
    expect(await current()).toHaveTextContent('two');
    fireEvent.click(await screen.findByRole('button', { name: '组织名册 · two' }));
    await waitFor(() => expect(harnessRoute()).toMatchObject({ page: 'org', orgId: 'group-two', tab: 'members' }));
    expect(m.port.calls.filter(c => ['org.create', 'org.join', 'org.use'].includes(c.method))).toEqual([]);
  });

  it('retries a failed explicit check without opening a form or replaying a write', async () => {
    const m = membership();
    await renderOrgShell(m.port);
    await waitFor(entry);
    m.respond(() => { throw new Error('offline'); });
    fireEvent.click(entry());
    const retry = await screen.findByRole('button', { name: '组织读取失败，重新读取' });
    expect(dialog()).toBeNull();
    m.respond(listed);
    fireEvent.click(retry);
    expect(await current()).toHaveTextContent('two');
    expect(m.reads()).toBe(3);
    expect(dialog()).toBeNull();
  });

  it.each(['leave', 'refresh', 'unmount'])('discards a late empty result on %s', async action => {
    const m = membership();
    const view = await renderOrgShell(m.port);
    await waitFor(entry);
    let finish!: (value: unknown) => void;
    m.respond(() => new Promise(resolve => { finish = resolve; }));
    fireEvent.click(entry());
    expect(dialog()).toBeNull();
    expect(m.reads()).toBe(2);
    m.respond(listed);
    if (action === 'leave') await act(async () => harnessShell().backToChat());
    if (action === 'refresh') await act(async () => { await refreshOrgList(); });
    if (action === 'unmount') view.unmount();
    await act(async () => finish(orgList([])));
    expect(dialog()).toBeNull();
    if (action === 'refresh') {
      expect(await current()).toHaveTextContent('two');
      expect(screen.queryByRole('group', { name: '切换组织' })).toBeNull();
    }
  });

  it.each(['waiting-for-sync', 'partial'])('offers a read-only retry for %s', async state => {
    const m = membership();
    m.respond(() => ({ ...listed(), orgs: [{
      ...listed().orgs[1], state: state === 'partial' ? 'partial' : 'active',
      authority: {
        policy: 'owner-grant', authorities: ['node-1'], eligibleDevices: ['node-1'],
        syncState: state === 'partial' ? 'ready' : state, localRole: null, leaseRemainingSeconds: null,
      },
    }] }));
    await renderOrgShell(m.port);
    fireEvent.click(await current());
    expect(screen.getByText(state === 'partial' ? /请核对加入结果/ : /等待组织同步，点击重新读取/)).toBeInTheDocument();
    m.respond(listed);
    fireEvent.click(within(screen.getByRole('group', { name: '切换组织' })).getByRole('button', { name: state === 'partial' ? 'two' : '已授权，等待组织同步' }));
    await waitFor(() => expect(m.reads()).toBe(2));
    expect(await current()).toHaveTextContent('two');
  });
});
