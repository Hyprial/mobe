import { act, fireEvent, render, screen } from '@testing-library/react';
import { TransportError } from '../../../../../src/client';
import {
  createOrgLiveSource, OrgDialogScreen, OrgDomainProvider, OrgSwitcherScreen,
  type OrgDomainSource, type OrgEntryShell, type OrgGateway, type OrgStore,
} from '../../../../../src/features/org';
import { orgBackendFor } from '../../../../support/org-backend';
import { stubRadixPointerApis } from '../../org-render';
import { callsFor, diagnostics, fakePort, LIST_EMPTY, LIST_OWNER_AND_MEMBER, SAMPLE_ADDRESS, SAMPLE_ORG_ID } from '../helpers';

beforeAll(stubRadixPointerApis);

const target = { ...LIST_OWNER_AND_MEMBER.orgs[0], org: `group-${SAMPLE_ORG_ID}`, role: 'member' };
const owner = 'me';

async function mountReview(flow: 'join' | 'request', empty = false) {
  let listed = flow === 'join';
  let revoked = false;
  let canRead = true;
  let denyTarget = '';
  let deviceId = 'desktop-a';
  let waiting: Promise<void> | undefined;
  const port = fakePort(method => {
    if (method === 'org.list') return listed ? { orgs: [target], leftOrgs: [] } : LIST_EMPTY;
    if (method === 'org.request' || method === 'org.join') {
      listed = true;
      throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timed out', diagnostics('unknown', method));
    }
    if (method === 'targets') return { targets: [] };
    if (method === 'org.network') {
      const self = { owner, deviceId };
      return { orgs: [target.org], directory: { [target.org]: [self] }, self, unavailableOrgs: [], dataProblems: [] };
    }
    if (method === 'orgfs.members') {
      const roster = revoked ? { members: [], identityError: 'MEMBER_REVOKED' } : { members: [{
        space_id: SAMPLE_ORG_ID, user: 'user:' + owner, uidRef: 'u.ou_aaaaaaaaaaaaaaaa',
        mode: 'rw', added_by: 'user:owner', added_at: '2026-12-09T09:30:00Z',
      }] };
      return waiting ? waiting.then(() => roster) : roster;
    }
    return {};
  });
  let gateway!: OrgGateway;
  let store!: OrgStore;
  const live = createOrgLiveSource(orgBackendFor(port), (method, params) => {
    const input = params as { spaceId?: string; org?: string } | undefined;
    const denied = method === 'orgfs.members' && !canRead || method === denyTarget
      && (input?.spaceId === SAMPLE_ORG_ID || input?.org === target.org);
    return denied ? { available: false, code: 'FORBIDDEN' } : { available: true };
  });
  const source: OrgDomainSource = { ...live, createGateway(value) {
    store = value;
    gateway = live.createGateway(value);
    return gateway;
  } };
  const shell: OrgEntryShell = {
    currentOrgId: null, setCurrentOrgId: vi.fn(), popover: 'org-dialog', openPopover: vi.fn(),
    closePopover: vi.fn(), navigate: vi.fn(), toast: vi.fn(),
  };
  const tree = (switcher: boolean, ready = true) => (
    <OrgDomainProvider source={source}>
      {switcher
        ? <OrgSwitcherScreen shell={shell} manage roster owner={ready ? owner : undefined} />
        : <OrgDialogScreen shell={shell} accountName={owner} accountOwner={owner} deviceReady={ready} initialMode={flow} />}
    </OrgDomainProvider>
  );
  const view = await act(async () => render(tree(false)));
  const join = flow === 'join';
  const field = join ? screen.getByLabelText('邀请码或邀请链接') : screen.getByLabelText(/^组织地址/, { selector: 'input' });
  fireEvent.change(field, { target: { value: join ? 'v4.example' : SAMPLE_ADDRESS } });
  await act(async () => { fireEvent.submit(field.closest('form')!); });
  if (join) {
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '核对组织列表' })); });
    expect(shell.openPopover).toHaveBeenCalledWith('org-switcher');
    view.rerender(tree(true));
  } else if (!empty) {
    await act(async () => { await gateway.refresh(null, { listOnly: true }); });
  }
  const verify = async () => {
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: join ? '核实名册' : '再次查询' })); });
  };
  const refresh = async (change: string) => {
    await act(async () => {
      if (['permission', 'org.network', 'orgfs.members', 'restore'].includes(change)) {
        canRead = change !== 'permission';
        denyTarget = change;
        view.rerender(tree(join));
      } else if (change === 'left') store.update(snapshot => ({ ...snapshot, leftOrgs: [target.org] }));
      else if (change === 'removed') {
        listed = false;
        await gateway.refresh(null, { listOnly: true });
      } else {
        revoked = change === 'revoked';
        if (change === 'device') deviceId = 'desktop-b';
        await gateway.loadOrgDetail(target.org);
      }
    });
  };
  const pause = () => {
    let resume!: () => void;
    waiting = new Promise(resolve => { resume = resolve; });
    return async () => { await act(async () => { resume(); }); };
  };
  const noWrite = () => {
    expect(callsFor(port, join ? 'org.join' : 'org.request')).toHaveLength(1);
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    expect(shell.navigate).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
  };
  return { verify, refresh, pause, noWrite, ready: (ready: boolean) => view.rerender(tree(join, ready)) };
}

describe.each(['request', 'join'] as const)('read-only verification after a missing %s receipt', flow => {
  it.each(['revoked', 'left', 'device', 'removed', 'permission', 'org.network', 'orgfs.members'])('invalidates the checked seat after a %s update', async reason => {
    const { verify, refresh, noWrite } = await mountReview(flow);
    await verify();
    expect(screen.getByText(/已核实/)).toBeVisible();
    await refresh(reason);
    expect(screen.queryByText(/已核实/)).toBeNull();
    expect(screen.getByText(/待核实/)).toBeVisible();
    await refresh('restore');
    expect(screen.queryByText(/已核实/)).toBeNull();
    noWrite();
  });

  it('discards a pending read across a target permission round trip', async () => {
    const { verify, refresh, pause, noWrite } = await mountReview(flow);
    const resume = pause();
    await verify();
    await refresh('orgfs.members');
    await refresh('restore');
    await resume();
    expect(screen.queryByText(/已核实/)).toBeNull();
    expect(screen.getByText(/待核实/)).toBeVisible();
    noWrite();
  });

  it('ignores a delayed verification after a change to leftOrgs alone', async () => {
    const { verify, refresh, pause, noWrite } = await mountReview(flow);
    const resume = pause();
    await verify();
    await refresh('left');
    await resume();
    expect(screen.queryByText(/已核实/)).toBeNull();
    expect(screen.getByText(/待核实/)).toBeVisible();
    noWrite();
  });

  it('invalidates the current round when device readiness is lost and restored', async () => {
    const { verify, pause, ready, noWrite } = await mountReview(flow);
    const resume = pause();
    await verify();
    ready(false);
    ready(true);
    await resume();
    expect(screen.queryByText(/已核实/)).toBeNull();
    noWrite();
  });
});

it('does not infer the original invitation result from membership of a manually selected existing organisation', async () => {
  const { verify, noWrite } = await mountReview('join');
  await verify();
  expect(screen.getByText(/已核实所选组织的当前成员资格，原邀请结果仍未知/)).toBeVisible();
  expect(screen.queryByText(/已加入组织/)).toBeNull();
  noWrite();
});

it('accepts a fresh verification despite an unchanged empty cache and drops it during the next read', async () => {
  const { verify, pause, noWrite } = await mountReview('request', true);
  await verify();
  expect(screen.getByText(/已核实当前成员资格，原申请结果仍未知/)).toBeVisible();
  const resume = pause();
  await verify();
  expect(screen.queryByText(/已核实/)).toBeNull();
  await resume();
  expect(screen.getByText(/已核实当前成员资格，原申请结果仍未知/)).toBeVisible();
  noWrite();
});
