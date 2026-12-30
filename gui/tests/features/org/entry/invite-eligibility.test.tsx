import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import {
  createOrgLiveSource, OrgDialogScreen, OrgDomainProvider, type OrgDomainSource, type OrgEntryShell, type OrgGateway,
} from '../../../../src/features/org';
import { orgBackendFor } from '../../../support/org-backend';
import { domainError, JOIN_SPACE_ID, joinResult, orgList, orgPortDouble } from '../../../support/org/shell-harness';

const org = 'group-' + JOIN_SPACE_ID;
const owner = 'me';
const self = { owner, deviceId: 'this-desktop' };

type RosterState = 'member' | 'missing' | 'duplicate' | 'MEMBER_REVOKED' | 'ORG_ACTION_NOT_AUTHORIZED'
  | 'unlisted' | 'pending-role' | 'different-space';

async function join(held = false, initial?: RosterState, version: 'v3' | 'v4' = 'v4') {
  const deviceOnly = version === 'v3';
  let joined = false;
  let roster: RosterState = initial ?? 'member';
  let hasDirectory = true;
  let wait: Promise<void> | undefined;
  let denied = false;
  const port = orgPortDouble(async method => {
    if (method === 'org.join.preview') {
      return { name: 'partner', spaceId: JOIN_SPACE_ID, expiresAtMs: Date.now() + 60_000, operationId: 'checked' };
    }
    if (method === 'org.join' || method === 'org.join.confirm') {
      joined = true;
      return joinResult(org);
    }
    if (method === 'org.list') {
      const spaceId = roster === 'different-space' ? 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa' : JOIN_SPACE_ID;
      const target = { org, name: 'partner', spaceId, role: roster === 'pending-role' ? null : 'member' as const };
      return orgList([
        ...(deviceOnly ? [{ org: 'group-original', current: true }] : []),
        ...(joined && roster !== 'unlisted' ? [target] : []),
      ]);
    }
    if (method === 'org.network') {
      return {
        self, orgs: [org], directory: { [org]: [{ ...self, presence: 'online', updatedAt: '1' }] },
        paneStatus: { directory: { available: hasDirectory }, mappedPeers: { available: false }, sidecar: { available: false } },
        unavailableOrgs: [], dataProblems: [],
      };
    }
    if (method === 'orgfs.spaces') {
      return { spaces: [{ space_id: JOIN_SPACE_ID, name: 'partner', owner: 'user:owner', created_at: '1' }] };
    }
    if (method === 'orgfs.members') {
      if (roster === 'ORG_ACTION_NOT_AUTHORIZED') throw domainError(roster, method, 'dispatched');
      if (roster === 'MEMBER_REVOKED') return { members: [], identityError: roster };
      const members = roster === 'missing' ? [] : [{
        space_id: JOIN_SPACE_ID, user: 'user:' + owner, uidRef: 'u.ou_aaaaaaaaaaaaaaaa',
        mode: 'rw', added_by: 'user:owner', added_at: '2026-12-09T09:30:00Z',
      }];
      if (roster === 'duplicate') members.push({ ...members[0], uidRef: 'u.ou_bbbbbbbbbbbbbbbb' });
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
  let gateway: OrgGateway;
  const live = createOrgLiveSource(orgBackendFor(port), method => ({ available: !denied || method !== 'orgfs.members' }));
  const source: OrgDomainSource = { ...live, createGateway(store) {
    gateway = live.createGateway(store);
    return gateway;
  } };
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
    fireEvent.change(input, { target: { value: version + '.example' } });
    await act(async () => { fireEvent.submit(input); });
    if (deviceOnly) {
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '确认加入' })); });
    }
  }
  if (!deviceOnly && (!initial || initial === 'member')) {
    expect(screen.getByText('已加入 partner')).toBeVisible();
    expect(screen.getByRole('button', { name: '完成' })).toBeEnabled();
  }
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
    expect(port.calls.filter(call => call.method.startsWith('org.join')).map(call => call.method))
      .toEqual(deviceOnly ? ['org.join.preview', 'org.join.confirm'] : ['org.join']);
    expect(take).toHaveBeenCalledTimes(held ? 1 : 0);
    expect(shell.navigate).not.toHaveBeenCalled();
  };
  const refresh = async (value: RosterState, after?: () => void) => {
    roster = value;
    await act(async () => { await gateway.loadOrgDetail(org); after?.(); });
  };
  if (!initial) ready(false);
  return {
    shell, ready, review, pause, refresh, onlyJoinedOnce, reads: () => port.calls.slice(start),
    rosterReads: () => port.calls.slice(port.calls.findIndex(call => call.method === (deviceOnly ? 'org.join.confirm' : 'org.join')) + 1)
      .filter(call => call.method === 'orgfs.members').map(call => call.params.spaceId),
    move: () => { roster = 'different-space'; },
    revoke: () => { roster = 'missing'; },
    restore: (directory = true) => { roster = 'member'; hasDirectory = directory; },
    permit: (allowed: boolean) => { denied = !allowed; ready(true); },
  };
}

describe('device-only invitation confirmation', () => {
  it.each(['member', 'unlisted'] as const)('keeps the direct switch for a valid %s receipt', async initial => {
    const { shell, onlyJoinedOnce, rosterReads } = await join(false, initial, 'v3');
    expect(shell.setCurrentOrgId).toHaveBeenCalledWith(org);
    expect(shell.closePopover).toHaveBeenCalledOnce();
    expect(rosterReads()).toEqual(initial === 'member' ? [JOIN_SPACE_ID] : []);
    onlyJoinedOnce();
  });

  it.each(['MEMBER_REVOKED', 'missing', 'duplicate'] as const)('does not switch on %s after confirmation', async initial => {
    const { shell, review, restore, onlyJoinedOnce, rosterReads } = await join(false, initial, 'v3');
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    expect(shell.toast).not.toHaveBeenCalled();
    expect(shell.closePopover).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog')).toHaveTextContent('加入请求已提交');
    expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
    expect(rosterReads()).toEqual([JOIN_SPACE_ID]);
    restore();
    await review();
    fireEvent.click(screen.getByRole('button', { name: '完成' }));
    expect(shell.setCurrentOrgId).toHaveBeenCalledWith(org);
    onlyJoinedOnce();
  });

  it('does not read another directory when the space changes before a manual check', async () => {
    const { shell, review, move, restore, onlyJoinedOnce, rosterReads } = await join(false, 'MEMBER_REVOKED', 'v3');
    move();
    await review();
    expect(rosterReads()).toEqual([JOIN_SPACE_ID]);
    expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    restore();
    await review();
    fireEvent.click(screen.getByRole('button', { name: '完成' }));
    expect(shell.setCurrentOrgId).toHaveBeenCalledWith(org);
    onlyJoinedOnce();
  });

  it('does not read another directory when the listed space disagrees with the confirmation', async () => {
    const { shell, onlyJoinedOnce, rosterReads } = await join(false, 'different-space', 'v3');
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    expect(rosterReads()).toEqual([]);
    onlyJoinedOnce();
  });
});

describe('link invitation with the same organisation ID in a different space', () => {
  it('does not read a mismatched directory while looking up a pending organisation name', async () => {
    const { shell, onlyJoinedOnce, rosterReads, move, review, restore } = await join(false, 'unlisted');
    expect(screen.getByText('已加入组织，名称同步中')).toBeVisible();
    move();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新读取组织名称' })); });
    expect(rosterReads()).toEqual([]);
    expect(screen.getByRole('dialog')).toHaveTextContent('加入请求已提交');
    expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    restore();
    await review();
    expect(rosterReads()).toEqual([JOIN_SPACE_ID]);
    fireEvent.click(screen.getByRole('button', { name: '完成' }));
    expect(shell.setCurrentOrgId).toHaveBeenCalledWith(org);
    onlyJoinedOnce();
  });

  it('keeps the current selection on close without reading the other directory', async () => {
    const { shell, onlyJoinedOnce, rosterReads } = await join(false, 'different-space');
    expect(rosterReads()).toEqual([]);
    expect(screen.getByRole('dialog')).toHaveTextContent('加入请求已提交');
    expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    onlyJoinedOnce();
  });

  it('retains the receipt and verifies only its original directory after recovery', async () => {
    const { shell, onlyJoinedOnce, rosterReads, review, restore } = await join(true, 'different-space');
    expect(screen.queryByText('已加入 partner')).toBeNull();
    await review();
    expect(rosterReads()).toEqual([]);
    expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    restore();
    await review();
    expect(rosterReads()).toEqual([JOIN_SPACE_ID]);
    expect(screen.getByRole('button', { name: '完成' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: '完成' }));
    expect(shell.setCurrentOrgId).toHaveBeenCalledWith(org);
    onlyJoinedOnce();
  });
});

it('checks the freshly listed role if the first read had none', async () => {
  const { shell, review, restore, onlyJoinedOnce } = await join(false, 'pending-role');
  expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
  restore();
  await review();
  fireEvent.click(screen.getByRole('button', { name: '完成' }));
  expect(shell.setCurrentOrgId).toHaveBeenCalledWith(org);
  onlyJoinedOnce();
});

describe('roster updates while the device stays ready', () => {
  it.each(['MEMBER_REVOKED', 'ORG_ACTION_NOT_AUTHORIZED', 'missing', 'duplicate'] as const)(
    'keeps a submitted invitation unconfirmed on a %s first read', async state => {
      const { shell, onlyJoinedOnce } = await join(false, state);
      expect(screen.queryByText('已加入 partner')).toBeNull();
      expect(screen.getByRole('dialog')).toHaveTextContent('加入请求已提交');
      expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
      fireEvent.click(screen.getByRole('button', { name: '关闭' }));
      expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
      onlyJoinedOnce();
    },
  );

  it.each(['完成', '关闭'])('uses the current roster for %s even before the next render', async action => {
    const { shell, refresh, onlyJoinedOnce } = await join(false, 'member');
    const button = screen.getByRole('button', { name: action });
    await refresh('MEMBER_REVOKED', () => fireEvent.click(button));
    expect(shell.closePopover).toHaveBeenCalledOnce();
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    onlyJoinedOnce();
  });

  it.each(['完成', '关闭'])('withdraws a shown success before %s and waits for a read-only check', async action => {
    const { shell, refresh, onlyJoinedOnce, review, reads } = await join(true, 'member');
    await refresh('MEMBER_REVOKED');
    expect(screen.queryByText('已加入 partner')).toBeNull();
    expect(screen.getByRole('dialog')).toHaveTextContent('加入请求已提交');
    expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
    await refresh('member');
    expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
    const before = reads().length;
    await review();
    expect(reads().slice(before)).toEqual([
      { method: 'org.list', params: {} },
      { method: 'org.network', params: { org } },
      { method: 'orgfs.members', params: { spaceId: JOIN_SPACE_ID } },
    ]);
    expect(screen.getByRole('button', { name: '完成' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: action }));
    expect(shell.setCurrentOrgId).toHaveBeenCalledWith(org);
    onlyJoinedOnce();
  });

  it('can recover on demand after revocation without relying on another page to refresh the roster', async () => {
    const { review, restore, onlyJoinedOnce, refresh, shell } = await join(false, 'member');
    await refresh('MEMBER_REVOKED');
    await review();
    expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
    restore(false);
    await review();
    expect(screen.getByRole('button', { name: '完成' })).toBeDisabled();
    restore();
    await review();
    expect(screen.getByRole('button', { name: '完成' })).toBeEnabled();
    await refresh('MEMBER_REVOKED');
    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    onlyJoinedOnce();
  });
});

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
