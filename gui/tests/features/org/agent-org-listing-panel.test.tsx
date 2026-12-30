import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import {
  AgentOrgPanel,
  OrgDomainProvider,
  UNWIRED_SNAPSHOT,
  UNWIRED_SOURCE,
  type OrgDomainSnapshot,
  type OrgSummary,
} from '../../../src/features/org';
import type { AgentOrgListingApi } from '../../../src/features/org/impl/api/agent-org-listing';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';

const first = `a.${'a'.repeat(26)}`;
const second = `a.${'b'.repeat(26)}`;
type ListAnswer = Awaited<ReturnType<AgentOrgListingApi['list']>>;
type WriteAnswer = Awaited<ReturnType<AgentOrgListingApi['setListed']>>;
const row = { spaceId: '10000000-0000-4000-8000-000000000001', org: 'Example team', listed: true };
const unlisted = { ...row, listed: false };
const other = { spaceId: '10000000-0000-4000-8000-000000000002', org: 'Other team', listed: true };
const saved = '已保存。其他成员的设备同步后更新。';

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function setup() {
  const list = vi.fn<AgentOrgListingApi['list']>().mockResolvedValue({ kind: 'ok', value: [row] });
  const setListed = vi.fn<AgentOrgListingApi['setListed']>().mockResolvedValue({ kind: 'ok', value: unlisted });
  const toast = vi.fn();
  const source = { ...UNWIRED_SOURCE, agentListing: { list, setListed } };
  const panel = (agentId = first) => (
    <OrgDomainProvider source={source}>
      <AgentOrgPanel agentId={agentId} agentName={agentId === first ? 'Writer' : 'Editor'} dispatch={vi.fn()} onListingSaved={toast} />
    </OrgDomainProvider>
  );
  return { list, setListed, panel, toast };
}

async function openRemove(org = 'Example team') {
  fireEvent.click(await screen.findByRole('button', { name: `移出清单：${org}` }));
  return within(screen.getByRole('dialog')).getByRole('button', { name: '移出' });
}

it('keeps a removed row, confirms only removal and uses the same saved notice for both writes', async () => {
  const { panel, setListed, toast } = setup();
  render(panel());
  expect(screen.getByText('正在读取组织清单')).toBeVisible();
  const confirm = await openRemove();
  expect(screen.getByText('把 Agent「Writer」移出「Example team」的清单？')).toBeVisible();
  expect(setListed).not.toHaveBeenCalled();
  fireEvent.click(confirm);
  expect(await screen.findByText('未列出')).toBeVisible();
  expect(screen.getByText('Example team')).toBeVisible();
  expect(setListed).toHaveBeenCalledWith(first, row.spaceId, false);
  setListed.mockResolvedValueOnce({ kind: 'ok', value: row });
  fireEvent.click(screen.getByRole('button', { name: '放回清单：Example team' }));
  await screen.findByRole('button', { name: '移出清单：Example team' });
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(setListed).toHaveBeenLastCalledWith(first, row.spaceId, true);
  expect(toast.mock.calls).toEqual([[saved], [saved]]);
});

it('shows an empty state and has no listing actions without the capability', async () => {
  const { panel, list } = setup();
  list.mockResolvedValueOnce({ kind: 'ok', value: [] });
  const view = render(panel());
  expect(await screen.findByText('未关联组织。')).toBeVisible();
  view.rerender(<OrgDomainProvider source={UNWIRED_SOURCE}>
    <AgentOrgPanel agentId={first} agentName="Writer" dispatch={vi.fn()} />
  </OrgDomainProvider>);
  expect(screen.queryByRole('button', { name: /移出清单|放回清单|加入组织/ })).toBeNull();
});

it('uses the list refusal to disable remote-device actions', async () => {
  const { panel, list, setListed } = setup();
  list.mockResolvedValueOnce({ kind: 'other-device' });
  render(panel());
  expect(await screen.findByText('请在运行它的设备上操作')).toBeVisible();
  for (const name of ['移出清单', '放回清单']) {
    const button = screen.getByRole('button', { name });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription('请在运行它的设备上操作');
  }
  expect(setListed).not.toHaveBeenCalled();
});

it('explains a missing listing and lets the user retry without reopening', async () => {
  const { panel, list, setListed } = setup();
  list.mockResolvedValueOnce({ kind: 'not-visible' }).mockResolvedValueOnce({ kind: 'other-device' });
  render(panel());
  expect(await screen.findByText('该 Agent 尚未出现在组织清单中，或已从清单移出。')).toBeVisible();
  expect(screen.queryByText('未能读取组织清单。')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
  expect(await screen.findByText('请在运行它的设备上操作')).toBeVisible();
  expect(setListed).not.toHaveBeenCalled();
});

it.each([['focus', window], ['visibilitychange', document]] as const)(
  'rechecks a missing listing on %s without overlapping reads',
  async (event, target) => {
    const { panel, list, setListed } = setup();
    const reread = deferred<ListAnswer>();
    list.mockResolvedValueOnce({ kind: 'not-visible' }).mockReturnValueOnce(reread.promise);
    const view = render(panel());
    await act(async () => {});
    expect(list).toHaveBeenCalledTimes(1);
    act(() => {
      target.dispatchEvent(new Event(event));
      target.dispatchEvent(new Event(event));
    });
    expect(list).toHaveBeenCalledTimes(2);
    await act(async () => reread.resolve({ kind: 'other-device' }));
    expect(await screen.findByText('请在运行它的设备上操作')).toBeVisible();
    fireEvent(target, new Event(event));
    view.unmount();
    fireEvent(target, new Event(event));
    expect(list).toHaveBeenCalledTimes(2);
    expect(setListed).not.toHaveBeenCalled();
  },
);

it('offers read and write retry while preserving the last known rows', async () => {
  const { panel, list, setListed, toast } = setup();
  list.mockResolvedValueOnce({ kind: 'error', retryable: true });
  setListed.mockResolvedValueOnce({ kind: 'error', retryable: true });
  render(panel());
  fireEvent.click(await screen.findByRole('button', { name: '重试读取' }));
  fireEvent.click(await openRemove());
  expect(await screen.findByText('未能保存组织清单。')).toBeVisible();
  expect(screen.getByText('Example team')).toBeVisible();
  expect(screen.queryByText('未列出')).toBeNull();
  expect(toast).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '重试保存' }));
  expect(await screen.findByText('未列出')).toBeVisible();
});

it('sends one write on a double click and rereads after an unknown outcome', async () => {
  const { panel, list, setListed, toast } = setup();
  const write = deferred<WriteAnswer>();
  const reread = deferred<ListAnswer>();
  list.mockResolvedValueOnce({ kind: 'ok', value: [unlisted] }).mockReturnValueOnce(reread.promise);
  setListed.mockReturnValueOnce(write.promise);
  render(panel());
  const add = await screen.findByRole('button', { name: '放回清单：Example team' });
  act(() => { add.click(); add.click(); });
  expect(setListed).toHaveBeenCalledTimes(1);
  await act(async () => write.resolve({ kind: 'unknown' }));
  expect(list).toHaveBeenCalledTimes(2);
  expect(screen.getByText('保存结果未确认，正在重新读取清单。')).toBeVisible();
  expect(screen.getByText('未列出')).toBeVisible();
  await act(async () => reread.resolve({ kind: 'ok', value: [row] }));
  expect(await screen.findByRole('button', { name: '移出清单：Example team' })).toBeEnabled();
  expect(screen.getByText('保存结果待核实，已重新读取清单。')).toBeVisible();
  expect(screen.queryByRole('button', { name: '重试保存' })).toBeNull();
  expect(toast).not.toHaveBeenCalled();
  expect(setListed).toHaveBeenCalledTimes(1);
});

it('retries a failed outcome check without repeating the write', async () => {
  const { panel, list, setListed, toast } = setup();
  const retry = deferred<ListAnswer>();
  list.mockResolvedValueOnce({ kind: 'ok', value: [unlisted] })
    .mockResolvedValueOnce({ kind: 'error', retryable: true }).mockReturnValueOnce(retry.promise);
  setListed.mockResolvedValueOnce({ kind: 'unknown' });
  render(panel());
  fireEvent.click(await screen.findByRole('button', { name: '放回清单：Example team' }));
  const readAgain = await screen.findByRole('button', { name: '重试读取' });
  expect(screen.getByRole('button', { name: '放回清单：Example team' })).toBeDisabled();
  expect(screen.getByText('未列出')).toBeVisible();
  act(() => { readAgain.click(); readAgain.click(); });
  expect(list).toHaveBeenCalledTimes(3);
  await act(async () => retry.resolve({ kind: 'ok', value: [row] }));
  expect(await screen.findByRole('button', { name: '移出清单：Example team' })).toBeEnabled();
  expect(setListed).toHaveBeenCalledTimes(1);
  expect(toast).not.toHaveBeenCalled();
});

it('explains a missing listing when reading back an unconfirmed write', async () => {
  const { panel, list, setListed, toast } = setup();
  list.mockResolvedValueOnce({ kind: 'ok', value: [unlisted] })
    .mockResolvedValueOnce({ kind: 'not-visible' }).mockResolvedValueOnce({ kind: 'ok', value: [row] });
  setListed.mockResolvedValueOnce({ kind: 'unknown' });
  render(panel());
  fireEvent.click(await screen.findByRole('button', { name: '放回清单：Example team' }));
  const readAgain = await screen.findByRole('button', { name: '重试读取' });
  expect(screen.getByText('该 Agent 尚未出现在组织清单中，或已从清单移出。')).toBeVisible();
  expect(screen.getByText('保存结果未确认。')).toBeVisible();
  expect(screen.getByRole('button', { name: '放回清单：Example team' })).toBeDisabled();
  fireEvent.click(readAgain);
  expect(await screen.findByText('保存结果待核实，已重新读取清单。')).toBeVisible();
  expect(setListed).toHaveBeenCalledTimes(1);
  expect(toast).not.toHaveBeenCalled();
});

it('drops late reads and writes when the Agent changes or the panel closes', async () => {
  const { panel, list, setListed, toast } = setup();
  const read = deferred<ListAnswer>();
  const write = deferred<WriteAnswer>();
  list.mockReturnValueOnce(read.promise).mockResolvedValueOnce({ kind: 'ok', value: [{ ...row, org: 'Current team' }] });
  setListed.mockReturnValueOnce(write.promise);
  const view = render(panel());
  view.rerender(panel(second));
  expect(await screen.findByText('Current team')).toBeVisible();
  await act(async () => read.resolve({ kind: 'ok', value: [row] }));
  expect(screen.queryByText('Example team')).toBeNull();
  fireEvent.click(await openRemove('Current team'));
  view.unmount();
  await act(async () => write.resolve({ kind: 'ok', value: unlisted }));
  await waitFor(() => expect(toast).not.toHaveBeenCalled());
});

it('keeps the other organization and sends one request for two clicks', async () => {
  const { panel, list, setListed } = setup();
  const write = deferred<WriteAnswer>();
  list.mockResolvedValueOnce({ kind: 'ok', value: [unlisted, { ...other, listed: false }] });
  setListed.mockReturnValueOnce(write.promise);
  render(panel());
  const add = await screen.findByRole('button', { name: '放回清单：Example team' });
  const addOther = screen.getByRole('button', { name: '放回清单：Other team' });
  act(() => { add.click(); addOther.click(); });
  expect(setListed.mock.calls).toEqual([[first, row.spaceId, true]]);
  await act(async () => write.resolve({ kind: 'ok', value: row }));
  expect(screen.getByRole('button', { name: '移出清单：Example team' })).toBeEnabled();
  expect(screen.getByRole('button', { name: '放回清单：Other team' })).toBeEnabled();
  expect(setListed).toHaveBeenCalledTimes(1);
});

it('offers another read after any failed read', async () => {
  const { panel, list } = setup();
  list.mockResolvedValueOnce({ kind: 'error', retryable: false });
  render(panel());
  fireEvent.click(await screen.findByRole('button', { name: '重试读取' }));
  expect(await screen.findByRole('button', { name: '移出清单：Example team' })).toBeEnabled();
});

it('falls back to the plain organization rows when the daemon does not serve the list', async () => {
  const { panel, list } = setup();
  list.mockResolvedValueOnce({ kind: 'unavailable', refusal: { code: 'METHOD_NOT_FOUND' } });
  render(panel());
  expect(await screen.findByText('组织状态未确认')).toBeVisible();
  expect(screen.queryByRole('button', { name: /清单|重试/ })).toBeNull();
});

it('locks the rows after a write finds the Agent on another device', async () => {
  const { panel, list, setListed, toast } = setup();
  list.mockResolvedValueOnce({ kind: 'ok', value: [unlisted] })
    .mockResolvedValueOnce({ kind: 'error', retryable: false }).mockResolvedValueOnce({ kind: 'other-device' });
  setListed.mockResolvedValueOnce({ kind: 'other-device' });
  render(panel());
  fireEvent.click(await screen.findByRole('button', { name: '放回清单：Example team' }));
  fireEvent.click(await screen.findByRole('button', { name: '重试读取' }));
  expect(await screen.findByText('请在运行它的设备上操作')).toBeVisible();
  expect(screen.queryByText('Example team')).toBeNull();
  expect(list).toHaveBeenCalledTimes(3);
  expect(setListed).toHaveBeenCalledTimes(1);
  expect(toast).not.toHaveBeenCalled();
});

it('notifies and keeps the row when a write is unavailable', async () => {
  const { panel, list, setListed, toast } = setup();
  list.mockResolvedValueOnce({ kind: 'ok', value: [unlisted] });
  setListed.mockResolvedValueOnce({ kind: 'unavailable', refusal: { code: 'METHOD_NOT_FOUND' } });
  renderWithNotifications(panel());
  fireEvent.click(await screen.findByRole('button', { name: '放回清单：Example team' }));
  await waitFor(() => expectUnavailableToast('放回清单暂不可用。'));
  expect(screen.getByRole('button', { name: '放回清单：Example team' })).toBeEnabled();
  expect(screen.getByText('未列出')).toBeVisible();
  expect(setListed).toHaveBeenCalledTimes(1);
  expect(toast).not.toHaveBeenCalled();
});

it('rereads after a refused write and drops the departed organization', async () => {
  const { panel, list, setListed, toast } = setup();
  list.mockResolvedValueOnce({ kind: 'ok', value: [unlisted, other] }).mockResolvedValueOnce({ kind: 'ok', value: [other] });
  setListed.mockResolvedValueOnce({ kind: 'refused' });
  render(panel());
  fireEvent.click(await screen.findByRole('button', { name: '放回清单：Example team' }));
  expect(await screen.findByText('未能保存，已重新读取清单。')).toBeVisible();
  expect(screen.queryByText('Example team')).toBeNull();
  expect(screen.getByRole('button', { name: '移出清单：Other team' })).toBeEnabled();
  expect(setListed).toHaveBeenCalledTimes(1);
  expect(toast).not.toHaveBeenCalled();
});

describe('while the active organizations change', () => {
  const summary = (id: string, lifecycle: OrgSummary['lifecycle'] = 'active') => ({ id, lifecycle }) as OrgSummary;
  const snapshot = (...orgs: OrgSummary[]): OrgDomainSnapshot => ({ ...UNWIRED_SNAPSHOT, status: 'ready', orgs });

  function live() {
    const world = setup();
    const source = { ...UNWIRED_SOURCE, agentListing: { list: world.list, setListed: world.setListed } };
    const view = (next: OrgDomainSnapshot) => (
      <OrgDomainProvider source={source} externalSnapshot={next}>
        <AgentOrgPanel agentId={first} agentName="Writer" dispatch={vi.fn()} onListingSaved={world.toast} />
      </OrgDomainProvider>
    );
    return { ...world, view };
  }

  it('reads once at first and again only when the active set differs', async () => {
    const { list, view } = live();
    const rendered = render(view(snapshot(summary('one'), summary('two'))));
    await screen.findByText('Example team');
    rendered.rerender(view(snapshot(summary('two'), summary('one'), summary('three', 'creating'))));
    await act(async () => {});
    expect(list).toHaveBeenCalledTimes(1);
    list.mockResolvedValueOnce({ kind: 'ok', value: [other] });
    rendered.rerender(view(snapshot(summary('two'))));
    expect(await screen.findByText('Other team')).toBeVisible();
    expect(screen.queryByText('Example team')).toBeNull();
    expect(list).toHaveBeenCalledTimes(2);
  });

  it('aborts the older read and ignores its late answer', async () => {
    const { list, view } = live();
    const late = deferred<ListAnswer>();
    list.mockReturnValueOnce(late.promise).mockResolvedValueOnce({ kind: 'ok', value: [other] });
    const rendered = render(view(snapshot(summary('one'), summary('two'))));
    await act(async () => {});
    rendered.rerender(view(snapshot(summary('two'))));
    expect(await screen.findByText('Other team')).toBeVisible();
    expect(list.mock.calls[0]?.[1].aborted).toBe(true);
    await act(async () => late.resolve({ kind: 'ok', value: [row] }));
    expect(screen.queryByText('Example team')).toBeNull();
    expect(screen.getByText('Other team')).toBeVisible();
  });

  it('closes an open confirmation before the reread', async () => {
    const { list, setListed, view } = live();
    const rendered = render(view(snapshot(summary('one'), summary('two'))));
    await openRemove();
    list.mockResolvedValueOnce({ kind: 'ok', value: [] });
    rendered.rerender(view(snapshot(summary('two'))));
    expect(await screen.findByText('未关联组织。')).toBeVisible();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(setListed).not.toHaveBeenCalled();
  });

  it('waits for a running write and keeps an unconfirmed result visible', async () => {
    const { list, setListed, view, toast } = live();
    const write = deferred<WriteAnswer>();
    const check = deferred<ListAnswer>();
    list.mockResolvedValueOnce({ kind: 'ok', value: [unlisted, other] }).mockReturnValueOnce(check.promise)
      .mockResolvedValueOnce({ kind: 'ok', value: [other] });
    setListed.mockReturnValueOnce(write.promise);
    const rendered = render(view(snapshot(summary('one'), summary('two'))));
    fireEvent.click(await screen.findByRole('button', { name: '放回清单：Example team' }));
    rendered.rerender(view(snapshot(summary('two'))));
    await act(async () => {});
    expect(list).toHaveBeenCalledTimes(1);
    await act(async () => write.resolve({ kind: 'unknown' }));
    expect(list).toHaveBeenCalledTimes(2);
    rendered.rerender(view(snapshot(summary('two'), summary('four'))));
    await act(async () => {});
    expect(await screen.findByText('保存结果待核实，已重新读取清单。')).toBeVisible();
    expect(list).toHaveBeenCalledTimes(3);
    await act(async () => check.resolve({ kind: 'ok', value: [unlisted, other] }));
    expect(screen.queryByText('Example team')).toBeNull();
    expect(screen.getByRole('button', { name: '移出清单：Other team' })).toBeEnabled();
    expect(setListed).toHaveBeenCalledTimes(1);
    expect(toast).not.toHaveBeenCalled();
  });

  it('rereads after a saved change when the set changed meanwhile', async () => {
    const { list, setListed, view } = live();
    const write = deferred<WriteAnswer>();
    list.mockResolvedValueOnce({ kind: 'ok', value: [unlisted, other] }).mockResolvedValueOnce({ kind: 'ok', value: [row] });
    setListed.mockReturnValueOnce(write.promise);
    const rendered = render(view(snapshot(summary('one'), summary('two'))));
    fireEvent.click(await screen.findByRole('button', { name: '放回清单：Example team' }));
    rendered.rerender(view(snapshot(summary('one'))));
    await act(async () => write.resolve({ kind: 'ok', value: row }));
    await waitFor(() => expect(screen.queryByText('Other team')).toBeNull());
    expect(screen.getByRole('button', { name: '移出清单：Example team' })).toBeEnabled();
    expect(list).toHaveBeenCalledTimes(2);
  });
});
