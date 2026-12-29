import { act, fireEvent, render, screen } from '@testing-library/react';
import { DomainError } from '../../../../../src/client';
import { createOrgLiveSource, OrgDialogScreen, OrgDomainProvider, type OrgDomainSource, type OrgEntryShell, type OrgGateway } from '../../../../../src/features/org';
import { orgBackendFor } from '../../../../support/org-backend';
import { stubRadixPointerApis } from '../../org-render';
import { callsFor, diagnostics, fakePort, SAMPLE_ADDRESS, SAMPLE_JOIN_RESULT, SAMPLE_ORG_ID } from '../helpers';

beforeAll(stubRadixPointerApis);

const key = `group-${SAMPLE_ORG_ID}`;
const target = { org: key, spaceId: SAMPLE_ORG_ID, name: 'target', state: 'active', role: 'member', devices: 1, authorityDevice: false };
const otherSpace = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const collision = { ...target, name: 'another-directory', spaceId: otherSpace };

async function mountRequest() {
  const receipts: Array<() => void> = [];
  let list: unknown = { orgs: [], leftOrgs: [] };
  let identityError: string | undefined;
  const port = fakePort(method => {
    if (method === 'org.list') return list;
    if (method === 'org.request') return new Promise(resolve => {
      receipts.push(() => resolve({ ...SAMPLE_JOIN_RESULT, org: key }));
    });
    if (method === 'targets') return { targets: [] };
    if (method === 'orgfs.members') {
      if (identityError === 'reject') throw new DomainError('MEMBER_REVOKED', 'revoked', null, diagnostics('dispatched', method));
      return { members: [], identityError };
    }
    return {};
  });
  let gateway: OrgGateway;
  function source(): OrgDomainSource {
    const live = createOrgLiveSource(orgBackendFor(port));
    return { ...live, createGateway(store) {
      gateway = live.createGateway(store);
      return gateway;
    } };
  }
  const shell: OrgEntryShell = {
    currentOrgId: 'original', setCurrentOrgId: vi.fn(), popover: 'org-dialog', openPopover: vi.fn(),
    closePopover: vi.fn(), navigate: vi.fn(), toast: vi.fn(),
  };
  const initial = source();
  const tree = (value = initial) => (
    <OrgDomainProvider source={value}>
      <OrgDialogScreen shell={{ ...shell }} accountName="display" accountOwner="first" deviceReady initialMode="request" />
    </OrgDomainProvider>
  );
  const view = await act(async () => render(tree()));
  const submit = async () => {
    const field = screen.getByLabelText(/^组织地址/, { selector: 'input' });
    fireEvent.change(field, { target: { value: SAMPLE_ADDRESS } });
    await act(async () => { fireEvent.submit(field.closest('form')!); });
  };
  const respond = (orgs: unknown[], error?: string, leftOrgs: string[] = []) => {
    list = { orgs, leftOrgs };
    identityError = error;
  };
  const resolve = async (n = 0) => { await act(async () => { receipts[n](); }); };
  const refresh = async (after?: () => void, checkEmpty = false) => {
    await act(async () => { await gateway.refresh(null, { checkEmpty }); after?.(); });
  };
  const rerender = async (value = initial) => { await act(async () => { view.rerender(tree(value)); }); };
  return { port, shell, submit, respond, resolve, refresh, rerender, source };
}

describe('organisation address receipts', () => {
  it('ignores old progress and completion across a source round trip with the same account and device', async () => {
    const { port, shell, submit, respond, resolve, rerender, source } = await mountRequest();
    await submit();
    await rerender(source());
    await rerender();
    respond([target]);
    await resolve();
    expect(screen.queryByLabelText('加入进度')).toBeNull();
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
    expect(screen.getByLabelText(/^组织地址/, { selector: 'input' })).toHaveValue('');
    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    expect(callsFor(port, 'org.request')).toHaveLength(1);
  });

  it.each([
    { what: 'the same id with a different space', rows: [collision] },
    { what: 'duplicate conflicting entries', rows: [target, collision] },
    { what: 'the same space under another id', rows: [{ ...target, org: 'another-id' }] },
    { what: 'an explicit exit', rows: [], left: [key] },
    { what: 'a revoked seat', rows: [target], error: 'MEMBER_REVOKED' },
    { what: 'an explicit refusal', rows: [target], error: 'reject' },
    { what: 'an identity conflict', rows: [target], error: 'MEMBER_CONFLICT' },
  ])('rejects a receipt contradicted by $what on reread', async ({ rows, error, left }) => {
    const { port, shell, submit, respond, resolve } = await mountRequest();
    await submit();
    respond(rows, error, left);
    await resolve();
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
    expect(screen.queryByText(/已加入|another-directory/)).toBeNull();
    expect(screen.getByRole('dialog')).toHaveTextContent(/暂不能切换|待核实|结果未知/);
    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    expect(callsFor(port, 'org.request')).toHaveLength(1);
  });

  it('uses the latest list even if completion is clicked in the same turn', async () => {
    const { shell, submit, respond, resolve, refresh } = await mountRequest();
    await submit();
    respond([target]);
    await resolve();
    const done = screen.getByRole('button', { name: '完成' });
    respond([collision]);
    await refresh(() => fireEvent.click(done));
    expect(shell.closePopover).toHaveBeenCalledOnce();
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
  });

  it('checks only the received target while the original organisation is still current', async () => {
    const { port, submit, respond, resolve } = await mountRequest();
    await submit();
    respond([{ ...collision, org: 'original', current: true }, target], 'MEMBER_REVOKED');
    await resolve();
    expect(callsFor(port, 'orgfs.members').map(call => call.params)).toEqual([{ spaceId: SAMPLE_ORG_ID }]);
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
    expect(screen.getByRole('dialog')).toHaveTextContent(/暂不能切换|待核实/);
  });

  it('never reads a conflicting directory when an id points to another space', async () => {
    const { port, submit, respond, resolve } = await mountRequest();
    await submit();
    respond([collision]);
    await resolve();
    expect(callsFor(port, 'orgfs.members')).toHaveLength(0);
    expect(callsFor(port, 'org.network')).toHaveLength(0);
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
  });

  it('invalidates a shown success when the source is replaced', async () => {
    const { shell, submit, respond, resolve, rerender, source } = await mountRequest();
    await submit();
    respond([target]);
    await resolve();
    expect(screen.getByRole('button', { name: '完成' })).toBeVisible();
    await rerender(source());
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
  });

  it('honours an explicit exit during an otherwise empty background membership check', async () => {
    const { shell, submit, respond, resolve, refresh } = await mountRequest();
    await submit();
    await resolve();
    expect(screen.getByRole('button', { name: '完成' })).toBeVisible();
    respond([], undefined, [key]);
    await refresh(undefined, true);
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
  });

  it.each([
    { what: 'the space changed', rows: [collision] },
    { what: 'the listed organisation disappeared', rows: [] },
    { what: 'the active role was lost', rows: [{ ...target, role: null }] },
    { what: 'membership was revoked', rows: [target], error: 'MEMBER_REVOKED' },
    { what: 'the roster conflicted', rows: [target], error: 'MEMBER_CONFLICT' },
  ])('does not select an outdated success after $what while the dialog remained open', async ({ rows, error }) => {
    const { port, shell, submit, respond, resolve, refresh } = await mountRequest();
    await submit();
    respond([target]);
    await resolve();
    expect(screen.getByRole('button', { name: '完成' })).toBeVisible();
    respond(rows, error);
    await refresh();
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
    expect(screen.queryByText(/已加入/)).toBeNull();
    respond([target]);
    await refresh();
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    expect(callsFor(port, 'org.request')).toHaveLength(1);
  });

  it.each([
    { what: 'a name still syncing', rows: [{ ...target, name: null }] },
    { what: 'a list still syncing', rows: [] },
    { what: 'a temporarily unavailable roster', rows: [target], error: 'AUTHORITY_UNREACHABLE' },
  ])('keeps a valid receipt across ordinary rerenders with $what', async ({ rows, error }) => {
    const { port, shell, submit, respond, resolve, rerender } = await mountRequest();
    await submit();
    await rerender();
    respond(rows, error);
    await resolve();
    await rerender();
    fireEvent.click(screen.getByRole('button', { name: '完成' }));
    expect(shell.setCurrentOrgId).toHaveBeenCalledExactlyOnceWith(key);
    expect(callsFor(port, 'org.request')).toHaveLength(1);
  });
});
