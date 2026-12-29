import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { harnessShell, notServed, orgList, orgPortDouble, renderOrgShell } from '../../../support/org/shell-harness';

const org = 'group-acme';
const space = 'space-group-acme';
const owner = 'u.ou_aaaaaaaaaaaaaaaa';
const member = 'u.ou_bbbbbbbbbbbbbbbb';

function roster() {
  const state = {
    owner: 'user:me', selfUid: owner, peerUid: member, machineOwner: 'user:me', duplicate: false,
    left: false, sharedSpace: false, deviceId: 'dev-a',
  };
  const port = orgPortDouble((method, params) => {
    switch (method) {
      case 'org.list':
        return {
          ...orgList([{ org, role: 'owner', current: true }, ...(state.sharedSpace ? [{ org: 'group-second', spaceId: space }] : [])]),
          leftOrgs: state.left ? [org] : [],
        };
      case 'targets':
        return { targets: [] };
      case 'hosts':
        return { hosts: [] };
      case 'org.network':
        return {
          orgs: [org], unavailableOrgs: [], dataProblems: [],
          self: { deviceId: state.deviceId, owner: 'user:me' },
          directory: { [org]: [{ deviceId: 'dev-a', owner: state.machineOwner, presence: 'online', updatedAt: '1' }] },
        };
      case 'orgfs.spaces':
        return { spaces: [{ space_id: space, name: org, owner: state.owner, created_at: '1' }] };
      case 'orgfs.members':
        return {
          members: ['user:me', 'user:bob', ...(state.duplicate ? ['bob'] : [])].map((user, index) => {
            const uidRef = index === 0 ? state.selfUid : index === 1 ? state.peerUid : 'u.ou_cccccccccccccccc';
            return {
              space_id: params.spaceId, user, mode: 'rw', added_by: 'user:me', added_at: String(index + 1),
              ...(uidRef ? { uidRef } : {}),
            };
          }),
        };
      case 'orgfs.status':
        return { space_id: params.spaceId };
      case 'orgfs.ls':
        return { nodes: [] };
      case 'org.remove':
        return params.confirmed ? { phase: 'pending-authority', operationId: 'preview' } : {
          phase: 'pending-confirmation', operationId: 'preview', deviceIds: ['dev-b'],
          expectedRevision: 7, tailnetId: 'tn', authorityDeviceId: 'dev-a',
        };
      default:
        return notServed(method);
    }
  });
  const open = async (invite = false) => {
    await renderOrgShell(port);
    await act(async () => {
      harnessShell().navigate(invite ? { page: 'org', orgId: org, tab: 'invites' } : { page: 'org-manage', orgId: org, tab: 'roster' });
    });
    return within(screen.getByRole('main'));
  };
  const writes = () => port.calls.filter(call => call.method === 'org.invite' || (call.method === 'org.remove' && call.params.confirmed));
  return { state, open, writes };
}

async function confirmRemoval(page: ReturnType<typeof within>, change: () => void) {
  fireEvent.click(await page.findByRole('button', { name: /^bob/ }));
  fireEvent.click(page.getByRole('button', { name: '移出组织' }));
  const dialog = within(await screen.findByRole('dialog', { name: '把 bob 移出 acme？' }));
  await dialog.findByText('dev-b');
  change();
  fireEvent.change(dialog.getByLabelText(/输入组织名确认/), { target: { value: 'acme' } });
  await act(async () => { fireEvent.click(dialog.getByRole('button', { name: '确认移除' })); });
}

describe('roster write authority', () => {
  it('hides owner actions when the directory owner is the selected peer', async () => {
    const { state, open } = roster();
    state.owner = 'user:bob';
    const page = await open();
    fireEvent.click(await page.findByRole('button', { name: /^bob/ }));
    expect(page.queryByRole('button', { name: '移出组织' })).toBeNull();
    expect(page.queryByRole('button', { name: '邀请成员' })).toBeNull();
  });

  it.each([
    { owner: 'user:bob' }, { selfUid: '' }, { peerUid: owner }, { machineOwner: 'user:bob' }, { deviceId: '' },
  ])('refuses to issue a link when repeated reads agree on conflicting evidence %o', async change => {
    const { state, open, writes } = roster();
    Object.assign(state, change);
    const page = await open(true);
    const submit = await page.findByRole('button', { name: '生成邀请链接' });
    await act(async () => { fireEvent.click(submit); });
    expect(writes()).toEqual([]);
  });

  it.each([
    { duplicate: true }, { peerUid: owner }, { left: true }, { sharedSpace: true }, { machineOwner: 'user:bob' },
  ])('refuses a conflicting reread after preview %o', async change => {
    const { state, open, writes } = roster();
    await confirmRemoval(await open(), () => Object.assign(state, change));
    expect(writes()).toEqual([]);
  });

  it('requires a target UID on a roster that provides identities', async () => {
    const { state, open } = roster();
    state.peerUid = '';
    const page = await open();
    fireEvent.click(await page.findByRole('button', { name: /^bob/ }));
    expect(page.queryByRole('button', { name: '移出组织' })).toBeNull();
  });

  it.each([true, false])('accepts consistent owner and member seats with identity support %s', async supported => {
    const { state, open, writes } = roster();
    if (!supported) state.selfUid = state.peerUid = '';
    await confirmRemoval(await open(), () => {});
    expect(writes().map(call => call.method)).toEqual(['org.remove']);
  });
});
