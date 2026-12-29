import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import {
  createOrgLiveSource, OrgDialogScreen, OrgDomainProvider, type OrgEntryShell,
} from '../../../../src/features/org';
import { orgBackendFor } from '../../../support/org-backend';
import { JOIN_SPACE_ID, joinResult, orgList, orgPortDouble } from '../../../support/org/shell-harness';

const org = 'group-' + JOIN_SPACE_ID;
const owner = 'me';
const self = { owner, deviceId: 'this-desktop' };

async function join(held = false) {
  let joined = false;
  let revoked = false;
  let wait: Promise<void> | undefined;
  let denied = false;
  const port = orgPortDouble(async method => {
    if (method === 'org.join') {
      joined = true;
      return joinResult(org);
    }
    if (method === 'org.list') return orgList(joined ? [{ org, name: 'partner', spaceId: JOIN_SPACE_ID }] : []);
    if (method === 'org.network') {
      return { self, orgs: [org], directory: { [org]: [self] }, unavailableOrgs: [], dataProblems: [] };
    }
    if (method === 'orgfs.members') {
      const members = revoked ? [] : [{
        space_id: JOIN_SPACE_ID, user: 'user:' + owner, uidRef: 'u.ou_aaaaaaaaaaaaaaaa',
        mode: 'rw', added_by: 'user:owner', added_at: '2026-12-09T09:30:00Z',
      }];
      if (wait) await wait;
      return { members };
    }
    if (method === 'targets') return { targets: [] };
    return {};
  });
  const shell: OrgEntryShell = {
    currentOrgId: 'group-original', setCurrentOrgId: vi.fn(), popover: 'org-dialog', openPopover: vi.fn(),
    closePopover: vi.fn(), navigate: vi.fn(), toast: vi.fn(),
  };
  const source = createOrgLiveSource(orgBackendFor(port), method => ({ available: !denied || method !== 'orgfs.members' }));
  const take = vi.fn(() => 'v4.example');
  const tree = (ready: boolean, accountOwner = owner) => (
    <OrgDomainProvider source={source}>
      <OrgDialogScreen shell={shell} accountName="display" accountOwner={accountOwner} deviceReady={ready} initialMode="join"
        held={held ? { ask: !joined, take, markShown: () => undefined } : undefined} />
    </OrgDomainProvider>
  );
  const view = await act(async () => render(tree(true)));
  if (held) {
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '加入组织' })); });
  } else {
    const input = screen.getByLabelText('邀请码或邀请链接');
    fireEvent.change(input, { target: { value: 'v4.example' } });
    await act(async () => { fireEvent.submit(input); });
  }
  expect(screen.getByText('已加入 partner')).toBeVisible();
  expect(screen.getByRole('button', { name: '完成' })).toBeEnabled();
  const start = port.calls.length;
  const ready = (value: boolean, accountOwner = owner) => view.rerender(tree(value, accountOwner));
  const review = async () => {
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '核实成员资格' })); });
  };
  const pause = () => {
    let resume!: () => void;
    wait = new Promise(resolve => { resume = resolve; });
    return async () => { await act(async () => { resume(); }); };
  };
  const onlyJoinedOnce = () => {
    expect(port.calls.filter(call => call.method.startsWith('org.join'))).toHaveLength(1);
    expect(take).toHaveBeenCalledTimes(held ? 1 : 0);
    expect(shell.navigate).not.toHaveBeenCalled();
  };
  ready(false);
  return {
    shell, ready, review, pause, onlyJoinedOnce, reads: () => port.calls.slice(start),
    revoke: () => { revoked = true; },
    permit: (allowed: boolean) => { denied = !allowed; ready(true); },
  };
}

describe.each([false, true])('device eligibility after a successful invitation, restored=%s', restored => {
  it.each(['完成', '关闭'])('cannot use the saved receipt on %s', async action => {
    const { shell, ready, reads, onlyJoinedOnce } = await join();
    if (restored) ready(true);
    const button = screen.getByRole('button', { name: action });
    fireEvent.click(button);
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    expect(shell.closePopover).toHaveBeenCalledTimes(action === '关闭' ? 1 : 0);
    expect(screen.getByRole('dialog')).toHaveTextContent('加入请求已提交');
    expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
    expect(screen.queryByLabelText('邀请码或邀请链接')).toBeNull();
    expect(reads()).toEqual([]);
    onlyJoinedOnce();
  });
});

it.each(['完成', '关闭'])('allows %s only after checking this membership without another join', async action => {
  const { shell, ready, reads, review, onlyJoinedOnce } = await join();
  ready(true);
  await review();
  expect(reads()).toEqual([
    { method: 'org.list', params: {} },
    { method: 'org.network', params: { org } },
    { method: 'orgfs.members', params: { spaceId: JOIN_SPACE_ID } },
  ]);
  expect(screen.getByRole('button', { name: '完成' })).toBeEnabled();
  expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: action }));
  expect(shell.setCurrentOrgId).toHaveBeenCalledWith(org);
  expect(shell.closePopover).toHaveBeenCalledOnce();
  onlyJoinedOnce();
});

it('does not transfer a submitted invitation to another account with the same display name', async () => {
  const { shell, ready, onlyJoinedOnce } = await join();
  ready(true, 'different');
  ready(true);
  expect(screen.queryByText(/加入请求已提交/)).toBeNull();
  expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '关闭' }));
  expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
  onlyJoinedOnce();
});

it.each(['device', 'permission'])('retires a checked login invitation on later %s loss', async change => {
  const { shell, ready, permit, review, onlyJoinedOnce } = await join(true);
  ready(true);
  await review();
  expect(screen.getByRole('button', { name: '完成' })).toBeEnabled();
  const update = change === 'device' ? ready : permit;
  update(false);
  update(true);
  expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '关闭' }));
  expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
  onlyJoinedOnce();
});

it('keeps the previous organisation when a fresh roster no longer contains the account', async () => {
  const { shell, ready, review, revoke, onlyJoinedOnce } = await join();
  ready(true);
  revoke();
  await review();
  expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '关闭' }));
  expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
  onlyJoinedOnce();
});

it.each(['device', 'permission'])('rejects late checks across a %s interruption', async change => {
  const { shell, ready, review, pause, permit, onlyJoinedOnce } = await join();
  ready(true);
  const resume = pause();
  await review();
  const update = change === 'device' ? ready : permit;
  update(false);
  update(true);
  await resume();
  expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '关闭' }));
  expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
  onlyJoinedOnce();
});
