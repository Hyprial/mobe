/**
 * Decision record (dev-org-request & NIT-R1/NIT-R2, 2026-12-09):
 * - Covers org.request join completion, REQUEST_PENDING explicit resume & submit
 *   locking, RATE_LIMITED cooldown, full contract rejection code Chinese mapping,
 *   ORG_ACTOR_TIMEOUT / transport-timeout unknown status, useCountdown first-frame
 *   semantics, and active REQUEST_PENDING countdown timer cleanup on unmount.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { authenticatedTestActions } from '../../../support/demo-baseline';
import { orgBackendFor } from '../../../support/org-backend';
import { harnessRoute, harnessViewedOrg, mountOrgShell, refreshOrgList, sidebar } from '../../../support/org/shell-harness';
import { DomainError, TransportError } from '../../../../src/client';
import { NotificationsProvider } from '../../../../src/components/notifications';
import { createOrgLiveSource, OrgDialogScreen, OrgDomainProvider, type OrgEntryShell } from '../../../../src/features/org';
import { ORG_COPY } from '../../../../src/features/org/impl/domain/copy';
import { useCountdown } from '../../../../src/features/org/impl/request/use-countdown';
import { stubRadixPointerApis } from '../org-render';
import {
  LIST_EMPTY,
  LIST_OWNER_AND_MEMBER,
  SAMPLE_ADDRESS,
  SAMPLE_ORG_ID,
  SAMPLE_JOIN_RESULT,
  callsFor,
  diagnostics,
  fakePort,
  networkResult,
  renderLive,
  openRequest,
  openRequestWithTimers,
} from './helpers';

beforeAll(stubRadixPointerApis);

async function mountAddressRequest(readList?: () => Promise<typeof LIST_EMPTY>) {
  const receipts: { resolve: (value: unknown) => void; reject: (error: Error) => void }[] = [];
  let allowed = true;
  const port = fakePort(method => {
    if (method === 'org.list') return readList?.() ?? LIST_EMPTY;
    if (method === 'org.request') return new Promise((resolve, reject) => receipts.push({ resolve, reject }));
    if (method === 'targets') return { targets: [] };
    return {};
  });
  const source = createOrgLiveSource(orgBackendFor(port), method =>
    method === 'org.request' && !allowed ? { available: false, code: 'FORBIDDEN' } : { available: true });
  const shell: OrgEntryShell = {
    currentOrgId: 'original', setCurrentOrgId: vi.fn(), popover: 'org-dialog', openPopover: vi.fn(),
    closePopover: vi.fn(), navigate: vi.fn(), toast: vi.fn(),
  };
  const dispatch = vi.fn();
  const tree = (owner: string | null = 'first', deviceReady = true) => (
    <NotificationsProvider dispatch={dispatch}>
      <OrgDomainProvider source={source}>
        <OrgDialogScreen shell={shell} accountName="同名" accountOwner={owner} deviceReady={deviceReady} initialMode="request" />
      </OrgDomainProvider>
    </NotificationsProvider>
  );
  const view = await act(async () => render(tree()));
  const input = () => screen.getByLabelText(/^组织地址/, { selector: 'input' });
  const submit = async () => {
    fireEvent.change(input(), { target: { value: SAMPLE_ADDRESS } });
    await act(async () => { fireEvent.submit(input().closest('form')!); });
  };
  const change = (owner?: string | null, ready?: boolean) => view.rerender(tree(owner, ready));
  return { receipts, shell, input, submit, change, dispatch, deny: () => { allowed = false; } };
}

function requestPending() {
  return new DomainError('REQUEST_PENDING', 'pending', { requestId: 'previous', retryAfterMs: 5000 }, diagnostics('dispatched', 'org.request'));
}

describe('address requests stay with the verified account and device', () => {
  it.each(['owner', 'device', 'session'])('ignores an old success and finalizer after %s recovery during another request', async reason => {
    const { receipts, shell, input, submit, change } = await mountAddressRequest();
    await submit();
    expect(receipts).toHaveLength(1);
    change(reason === 'owner' ? 'second' : reason === 'session' ? null : 'first', reason !== 'device');
    change();
    expect(input()).toHaveValue('');
    await submit();
    expect(receipts).toHaveLength(2);
    await act(async () => { receipts[0].resolve(SAMPLE_JOIN_RESULT); });
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
    expect(screen.getByText(ORG_COPY.requestJoining)).toBeVisible();
    expect(input()).toBeDisabled();
    await act(async () => { fireEvent.submit(input().closest('form')!); });
    expect(receipts).toHaveLength(2);
    await act(async () => { receipts[1].resolve(SAMPLE_JOIN_RESULT); });
    expect(screen.getByRole('button', { name: '完成' })).toBeVisible();
    change('second');
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
  });

  it.each(['pending', 'unknown'])('discards a late %s response after a same-name account round trip', async result => {
    const { receipts, input, submit, change } = await mountAddressRequest();
    await submit();
    change('second');
    change();
    await act(async () => {
      receipts[0].reject(result === 'pending' ? requestPending()
        : new TransportError('timeout', 'REQUEST_TIMEOUT', 'timed out', diagnostics('unknown', 'org.request')));
    });
    expect(screen.queryByRole('button', { name: ORG_COPY.resumeRequest })).toBeNull();
    expect(input()).toHaveValue('');
    expect(input()).toBeEnabled();
  });

  it.each(['account', 'device'])('drops a late membership lookup after changing %s', async reason => {
    let release!: (rows: typeof LIST_EMPTY) => void;
    let delay = false;
    const { receipts, input, submit, change } = await mountAddressRequest(() =>
      delay ? new Promise(resolve => { release = resolve; }) : Promise.resolve(LIST_EMPTY));
    await submit();
    await act(async () => { receipts[0].reject(new TransportError('timeout', 'REQUEST_TIMEOUT', 'timed out', diagnostics('unknown', 'org.request'))); });
    delay = true;
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '再次查询' })); });
    expect(release).toBeTypeOf('function');
    change(reason === 'account' ? 'second' : 'first', reason !== 'device');
    change();
    await act(async () => { release(LIST_EMPTY); });
    expect(input()).toHaveValue('');
    expect(screen.queryByRole('button', { name: '再次查询' })).toBeNull();
    expect(screen.getByRole('button', { name: '申请加入' })).toBeEnabled();
  });

  it('clears a prior pending address across a hidden tab without wiping an unrelated create draft', async () => {
    const { receipts, input, submit, change } = await mountAddressRequest();
    await submit();
    await act(async () => { receipts[0].reject(requestPending()); });
    expect(screen.getByText(/previous/)).toBeVisible();
    fireEvent.click(screen.getByRole('tab', { name: '创建' }));
    const create = screen.getByLabelText(/^组织名称/, { selector: 'input' });
    fireEvent.change(create, { target: { value: 'create-draft' } });
    change('second');
    expect(create).toHaveValue('create-draft');
    fireEvent.click(screen.getByRole('tab', { name: '申请加入' }));
    expect(input()).toHaveValue('');
    expect(screen.queryByText(/previous/)).toBeNull();
    expect(receipts).toHaveLength(1);
  });

  it('rechecks the current method permission when submitting a previously enabled form', async () => {
    const { receipts, input, deny, dispatch } = await mountAddressRequest();
    fireEvent.change(input(), { target: { value: SAMPLE_ADDRESS } });
    deny();
    await act(async () => { fireEvent.submit(input().closest('form')!); });
    expect(receipts).toHaveLength(0);
    expect(dispatch).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ type: 'push-notice' }));
  });

  it('does not resume a pending request after permission is withdrawn', async () => {
    const { receipts, submit, deny, dispatch } = await mountAddressRequest();
    await submit();
    vi.useFakeTimers();
    try {
      await act(async () => { receipts[0].reject(requestPending()); });
      await act(async () => vi.advanceTimersByTimeAsync(5500));
      const resume = screen.getByRole('button', { name: ORG_COPY.resumeRequest });
      expect(resume).toBeEnabled();
      deny();
      await act(async () => { fireEvent.click(resume); });
      expect(receipts).toHaveLength(1);
      expect(dispatch).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ type: 'push-notice' }));
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not select a completed request after permission is withdrawn', async () => {
    const { receipts, shell, submit, deny } = await mountAddressRequest();
    await submit();
    await act(async () => { receipts[0].resolve(SAMPLE_JOIN_RESULT); });
    const done = screen.getByRole('button', { name: '完成' });
    deny();
    fireEvent.click(done);
    expect(shell.closePopover).toHaveBeenCalledOnce();
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
  });
});

describe('org request mailbox: request join flow', () => {
  it('shows the current account and the unverified address target before a request, clearing the target on edit', async () => {
    const port = fakePort(method => method === 'org.list' ? LIST_EMPTY : {});
    const { user } = await renderLive(port);
    await openRequestWithTimers();
    const dialog = screen.getByRole('dialog');
    const input = within(dialog).getByLabelText(/^组织地址/, { selector: 'input' });
    fireEvent.change(input, { target: { value: SAMPLE_ADDRESS } });
    expect(dialog).toHaveTextContent('test@example.invalid');
    expect(dialog).toHaveTextContent(SAMPLE_ORG_ID);
    expect(dialog).toHaveTextContent(/地址中|来自地址|地址提供/);
    expect(dialog).toHaveTextContent(/未核验|尚未验证|未经核验/);
    expect(dialog).not.toHaveTextContent(SAMPLE_ADDRESS);
    fireEvent.change(input, { target: { value: 'invalid' } });
    expect(dialog).not.toHaveTextContent(SAMPLE_ORG_ID);
    await user.click(within(dialog).getByRole('button', { name: '关闭' }));
    expect(callsFor(port, 'org.request')).toHaveLength(0);
  });

  it.each(['account', 'device', 'session'])('does not send an address application without a verified %s', async missing => {
    const port = fakePort(method => method === 'org.list' ? LIST_EMPTY : {});
    const account = {
      ...authenticatedTestActions(),
      getAccountState: async () => ({
        account: {
          status: 'authenticated' as const,
          owner: missing === 'account' ? undefined : 'user-name',
          username: '同名',
          loginExpired: missing === 'session',
        },
        device: missing === 'device' ? { status: 'unknown' as const, message: '等待设备信息' } : { status: 'ready' as const },
      }),
    };
    await act(async () => mountOrgShell(port, { capabilities: { account } }));
    await openRequestWithTimers();
    const input = screen.getByLabelText(/^组织地址/, { selector: 'input' });
    fireEvent.change(input, { target: { value: SAMPLE_ADDRESS } });
    await act(async () => { fireEvent.submit(input.closest('form')!); });
    expect(callsFor(port, 'org.request')).toHaveLength(0);
    expect(screen.getByRole('button', { name: '申请加入' })).toBeDisabled();
    expect(screen.getByRole('dialog')).toHaveTextContent(missing === 'device' ? /设备状态未确认/ : /无法核对当前账号/);
  });

  it.each(['完成', '关闭'])('keeps the work page and focuses the joined organisation on %s', async close => {
    const former = LIST_OWNER_AND_MEMBER.orgs[1];
    const target = { ...LIST_OWNER_AND_MEMBER.orgs[0], org: `group-${SAMPLE_ORG_ID}`, role: 'member', authorityDevice: false };
    let joined = false;
    const port = fakePort(method => {
      if (method === 'org.list') return { orgs: joined ? [former, target] : [former], leftOrgs: [] };
      if (method === 'org.request') {
        joined = true;
        return { ...SAMPLE_JOIN_RESULT, org: target.org };
      }
      if (method === 'org.network') return networkResult({});
      if (method === 'targets') return { targets: [] };
      return {};
    });
    const { user } = await renderLive(port);
    const before = harnessRoute();
    const workspace = screen.getByRole('heading', { name: '探针页' });
    const trigger = await within(sidebar()).findByRole('button', { name: '当前组织，点击切换' });
    expect(trigger).toHaveAccessibleDescription(former.name);
    await user.click(trigger);
    const switcher = await screen.findByRole('group', { name: '切换组织' });
    await user.click(within(switcher).getByRole('button', { name: '加入或创建组织' }));
    const dialog = await screen.findByRole('dialog', { name: '加入或创建组织' });
    await user.click(within(dialog).getByRole('tab', { name: '申请加入' }));
    fireEvent.change(within(dialog).getByLabelText(/^组织地址/, { selector: 'input' }), { target: { value: SAMPLE_ADDRESS } });
    await user.click(within(dialog).getByRole('button', { name: '申请加入' }));
    expect(await within(dialog).findByText(`已加入 ${target.name}`)).toBeVisible();
    await user.click(within(dialog).getByRole('button', { name: close }));
    await waitFor(() => expect(harnessViewedOrg()).toBe(target.org));
    expect(dialog).not.toBeInTheDocument();
    expect(harnessRoute()).toEqual(before);
    expect(workspace).toBeVisible();
    expect(trigger).toHaveAccessibleDescription(target.name);
    expect(trigger).toHaveFocus();
    expect(callsFor(port, 'org.request')).toEqual([{ method: 'org.request', params: { address: SAMPLE_ADDRESS } }]);
    expect(callsFor(port, 'org.join')).toHaveLength(0);
    expect(callsFor(port, 'org.use')).toHaveLength(0);
  });

  it.each(['owner', 'member'])('recognizes an existing %s from the local list without submitting another request', async (role) => {
    const row = { ...LIST_OWNER_AND_MEMBER.orgs[0], org: `group-${SAMPLE_ORG_ID}`, role, authorityDevice: role === 'owner' };
    const port = fakePort((method) => {
      if (method === 'org.list') return { orgs: [row], leftOrgs: [] };
      if (method === 'org.network') return networkResult({});
      return {};
    });
    const { user } = await renderLive(port);
    await openRequestWithTimers();
    const input = screen.getByLabelText(/^组织地址/, { selector: 'input' });
    fireEvent.change(input, { target: { value: ` "${SAMPLE_ADDRESS}" ` } });
    const submit = screen.getByRole('button', { name: '申请加入' });
    expect(submit).toBeDisabled();
    expect(screen.getByText(/本机组织列表显示你已加入/)).toHaveTextContent(row.name);
    fireEvent.submit(input.closest('form')!);
    await user.click(submit);
    expect(callsFor(port, 'org.request')).toHaveLength(0);
    expect(callsFor(port, 'org.join')).toHaveLength(0);
    expect(screen.queryByLabelText('加入进度')).toBeNull();
    fireEvent.change(input, { target: { value: `${SAMPLE_ADDRESS}=` } });
    expect(screen.queryByText(/本机组织列表显示你已加入/)).toBeNull();
    expect(submit).toBeEnabled();
    await user.click(submit);
    expect(input).toHaveAttribute('aria-invalid', 'true');
    expect(callsFor(port, 'org.request')).toHaveLength(0);
  });

  it.each([
    ['a legacy directory', { org: 'group-old' }],
    ['a different space', { spaceId: 'ddddddda-1234-4234-8234-123456789abc' }],
    ['a canonical directory with a legacy status', { state: 'legacy-active' }],
    ['an unfinished membership', { state: 'partial' }],
  ] as const)('does not infer membership from %s', async (_, change) => {
    const row = { ...LIST_OWNER_AND_MEMBER.orgs[0], org: `group-${SAMPLE_ORG_ID}`, ...change };
    const port = fakePort((method) => {
      if (method === 'org.list') return { orgs: [row], leftOrgs: [] };
      if (method === 'org.network') return networkResult({});
      if (method === 'org.request') return SAMPLE_JOIN_RESULT;
      return {};
    });
    const { user } = await renderLive(port);
    await openRequestWithTimers();
    fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), { target: { value: SAMPLE_ADDRESS } });
    expect(screen.queryByText(/本机组织列表显示你已加入/)).toBeNull();
    await user.click(screen.getByRole('button', { name: '申请加入' }));
    expect(callsFor(port, 'org.request')).toEqual([{ method: 'org.request', params: { address: SAMPLE_ADDRESS } }]);
  });

  it.each(['pending', 'waiting-for-sync', 'ready'])('checks the same membership while sync is %s', async (syncState) => {
    const row = {
      ...LIST_OWNER_AND_MEMBER.orgs[0],
      org: `group-${SAMPLE_ORG_ID}`,
      authority: {
        policy: 'owner-grant', authorities: ['node-1'], eligibleDevices: ['node-1'], syncState,
        localRole: null, leaseRemainingSeconds: null,
      },
    };
    const port = fakePort((method) => {
      if (method === 'org.list') return { orgs: [row], leftOrgs: [] };
      if (method === 'org.network') return networkResult({});
      if (method === 'org.request') return SAMPLE_JOIN_RESULT;
      return {};
    });
    const { user } = await renderLive(port);
    await openRequestWithTimers();
    expect(callsFor(port, 'targets')).toContainEqual({ method: 'targets', params: { kind: 'agent' } });
    fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), { target: { value: SAMPLE_ADDRESS } });
    const submit = screen.getByRole('button', { name: '申请加入' });
    if (syncState === 'ready') {
      expect(screen.getByText(/本机组织列表显示你已加入/)).toHaveTextContent(row.name);
      expect(submit).toBeDisabled();
      await user.click(submit);
      expect(callsFor(port, 'org.request')).toHaveLength(0);
    } else {
      expect(screen.queryByText(/本机组织列表显示你已加入/)).toBeNull();
      expect(submit).toBeEnabled();
      await user.click(submit);
      expect(callsFor(port, 'org.request')).toEqual([{ method: 'org.request', params: { address: SAMPLE_ADDRESS } }]);
    }
    expect(callsFor(port, 'org.join')).toHaveLength(0);
  });

  it('completes org.request join with the same stepper and joined result as invite join', async () => {
    let joined = false;
    const port = fakePort((method) => {
      if (method === 'org.list') {
        return joined ? LIST_OWNER_AND_MEMBER : LIST_EMPTY;
      }
      if (method === 'org.request') {
        joined = true;
        return SAMPLE_JOIN_RESULT;
      }
      if (method === 'org.network') return networkResult({ 'group-mobe-dev': true });
      return {};
    });
    const { user } = await renderLive(port);
    await openRequest();

    const input = screen.getByLabelText(/^组织地址/, { selector: 'input' });
    await user.type(input, SAMPLE_ADDRESS);
    await user.click(screen.getByRole('button', { name: '申请加入' }));

    expect(callsFor(port, 'org.request')).toEqual([
      { method: 'org.request', params: { address: SAMPLE_ADDRESS } },
    ]);
    expect(await screen.findByText('已加入 mobe-dev')).toBeInTheDocument();
    expect(screen.getByLabelText('加入进度')).toBeInTheDocument();
    expect(screen.getByText('连接成员')).toBeInTheDocument();
    expect(input).toHaveValue('');
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it.each([
    { reason: 'holder-not-ready', shown: '申请未完成：对方设备还没准备好', absent: '组织服务暂时离线' },
    { reason: 'orgfs-closing', shown: '申请未完成：组织服务暂时离线', absent: '对方设备还没准备好' },
  ])('explains unavailable/$reason after a request', async ({ reason, shown, absent }) => {
    const port = fakePort((method) => {
      if (method === 'org.list') return LIST_EMPTY;
      if (method === 'org.request') {
        throw new DomainError('unavailable', 'unavailable', { reason }, diagnostics('dispatched', 'org.request'));
      }
      return {};
    });
    const { user } = await renderLive(port);
    await openRequest();

    fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), { target: { value: SAMPLE_ADDRESS } });
    await user.click(screen.getByRole('button', { name: '申请加入' }));

    expect(await screen.findByText(shown)).toBeInTheDocument();
    expect(screen.queryByText(new RegExp(absent))).toBeNull();
  });

  it('accepts matching operator decoration but submits the canonical v2 address bytes', async () => {
    let joined = false;
    const port = fakePort((method) => {
      if (method === 'org.list') return joined ? LIST_OWNER_AND_MEMBER : LIST_EMPTY;
      if (method === 'org.request') {
        joined = true;
        return SAMPLE_JOIN_RESULT;
      }
      if (method === 'org.network') return networkResult({ 'group-mobe-dev': true });
      return {};
    });
    const { user } = await renderLive(port);
    await openRequest();

    const input = screen.getByLabelText(/^组织地址/, { selector: 'input' });
    fireEvent.change(input, { target: { value: ` \n"${SAMPLE_ADDRESS}"\t ` } });
    await user.click(screen.getByRole('button', { name: '申请加入' }));

    expect(callsFor(port, 'org.request')).toEqual([
      { method: 'org.request', params: { address: SAMPLE_ADDRESS } },
    ]);
    expect(await screen.findByText('已加入 mobe-dev')).toBeInTheDocument();
  });

  it('keeps v1 and malformed v2 input at the field without calling org.request', async () => {
    const port = fakePort((method) => {
      if (method === 'org.list') return LIST_EMPTY;
      if (method === 'org.request') return SAMPLE_JOIN_RESULT;
      return {};
    });
    const { user } = await renderLive(port);
    await openRequest();

    const input = screen.getByLabelText(/^组织地址/, { selector: 'input' });
    for (const raw of [SAMPLE_ADDRESS.replace('mobe-org:v2:', 'mobe-org:v1:'), `${SAMPLE_ADDRESS}=`]) {
      fireEvent.change(input, { target: { value: raw } });
      await user.click(screen.getByRole('button', { name: '申请加入' }));
      expect(await screen.findByText('请粘贴有效的 mobe-org:v2: 组织地址')).toBeInTheDocument();
      expect(input).toHaveAttribute('aria-invalid', 'true');
    }
    expect(callsFor(port, 'org.request')).toHaveLength(0);
  });

  it('handles REQUEST_PENDING with disabled resume button until retryAfterMs and resumes with the same address', async () => {
    vi.useFakeTimers();
    try {
      let attempts = 0;
      const port = fakePort((method) => {
        if (method === 'org.list') {
          return attempts >= 2 ? LIST_OWNER_AND_MEMBER : LIST_EMPTY;
        }
        if (method === 'org.request') {
          attempts += 1;
          if (attempts === 1) {
            throw new DomainError(
              'REQUEST_PENDING',
              'awaiting authority reply',
              { requestId: 'AgICAgICAgICAgICAgICAg', retryAfterMs: 5000 },
              diagnostics('dispatched', 'org.request'),
            );
          }
          return SAMPLE_JOIN_RESULT;
        }
        if (method === 'org.network') return networkResult({ 'group-mobe-dev': true });
        return {};
      });

      await renderLive(port);

      await openRequestWithTimers();

      const input = screen.getByLabelText(/^组织地址/, { selector: 'input' });
      await act(async () => {
        fireEvent.change(input, { target: { value: SAMPLE_ADDRESS } });
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '申请加入' }));
        await Promise.resolve();
      });

      expect(screen.getByText('申请已提交，等待组织处理')).toBeInTheDocument();
      const resumeBtn = screen.getByRole('button', { name: '再次查询' });
      expect(resumeBtn).toBeDisabled();
      expect(callsFor(port, 'org.request')).toHaveLength(1);

      await act(async () => {
        vi.advanceTimersByTime(3000);
      });
      expect(resumeBtn).toBeDisabled();
      expect(callsFor(port, 'org.request')).toHaveLength(1);

      await act(async () => {
        vi.advanceTimersByTime(2500);
      });
      expect(resumeBtn).toBeEnabled();
      expect(callsFor(port, 'org.request')).toHaveLength(1);

      await act(async () => {
        fireEvent.click(resumeBtn);
        await Promise.resolve();
        await Promise.resolve();
      });

      expect(callsFor(port, 'org.request')).toEqual([
        { method: 'org.request', params: { address: SAMPLE_ADDRESS } },
        { method: 'org.request', params: { address: SAMPLE_ADDRESS } },
      ]);
      expect(screen.getByText('已加入 mobe-dev')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it.each(['submit', 'recheck'] as const)('keeps progress visible for a minute during address request %s', async (action) => {
    vi.useFakeTimers();
    try {
      let attempts = 0;
      let listedJoined = false;
      let complete!: (result: typeof SAMPLE_JOIN_RESULT) => void;
      const joined = new Promise<typeof SAMPLE_JOIN_RESULT>((resolve) => { complete = resolve; });
      const port = fakePort((method) => {
        if (method === 'org.list') return listedJoined ? LIST_OWNER_AND_MEMBER : LIST_EMPTY;
        if (method === 'org.request') {
          attempts += 1;
          if (action === 'recheck' && attempts === 1) {
            throw new DomainError(
              'REQUEST_PENDING',
              'awaiting authority reply',
              { requestId: 'AgICAgICAgICAgICAgICAg', retryAfterMs: 5000 },
              diagnostics('dispatched', 'org.request'),
            );
          }
          listedJoined = true;
          return joined;
        }
        return {};
      });
      await renderLive(port);
      await openRequestWithTimers();
      const input = screen.getByRole('textbox', { name: '组织地址' });
      const submit = screen.getByRole('button', { name: '申请加入' });
      await act(async () => {
        fireEvent.change(input, { target: { value: SAMPLE_ADDRESS } });
        fireEvent.click(submit);
      });
      if (action === 'recheck') {
        await act(async () => vi.advanceTimersByTimeAsync(5100));
        await act(async () => fireEvent.click(screen.getByRole('button', { name: '再次查询' })));
      }

      expect(submit).toBeDisabled();
      expect(submit).toHaveAttribute('aria-busy', 'true');
      expect(input).toBeDisabled();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000);
        fireEvent.submit(input.closest('form')!);
      });
      expect(submit).toBeDisabled();
      expect(callsFor(port, 'org.request')).toHaveLength(action === 'submit' ? 1 : 2);
      const progress = screen.getByText('正在处理加入申请…');
      expect(progress).toBeVisible();
      expect(progress.closest('[role="status"]')).not.toBeNull();
      expect(screen.getByLabelText('加入进度')).toBeVisible();

      await act(async () => complete(SAMPLE_JOIN_RESULT));
      expect(screen.queryByText('正在处理加入申请…')).not.toBeInTheDocument();
      expect(screen.getByText('已加入 mobe-dev')).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  });

  it('disables submit during RATE_LIMITED retryAfterMs cooldown and re-enables afterwards', async () => {
    vi.useFakeTimers();
    try {
      const port = fakePort((method) => {
        if (method === 'org.list') return LIST_EMPTY;
        if (method === 'org.request') {
          throw new DomainError(
            'RATE_LIMITED',
            'too many requests',
            { retryAfterMs: 4000 },
            diagnostics('dispatched', 'org.request'),
          );
        }
        return {};
      });
      await renderLive(port);

      await openRequestWithTimers();
      await act(async () => {
        fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), {
          target: { value: SAMPLE_ADDRESS },
        });
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '申请加入' }));
        await Promise.resolve();
      });

      const alert = screen.getByRole('alert');
      expect(alert).toHaveTextContent(/过于频繁/);
      const submitBtn = screen.getByRole('button', { name: '申请加入' });
      expect(submitBtn).toBeDisabled();

      await act(async () => {
        vi.advanceTimersByTime(4500);
      });
      expect(submitBtn).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('maps contract org.request rejection codes to Chinese messages without meaningless retry button', async () => {
    const cases: readonly [string, RegExp][] = [
      ['ORG_REQUESTS_CLOSED', /已关闭加入申请/],
      ['REQUEST_EXPIRED', /已过期/],
      ['MEMBER_CONFLICT', /组织无法确认当前账号与原成员记录一致/],
      ['INVALID_ARGUMENT', /地址无效|格式错误/],
      ['invalid-argument', /地址无效|格式错误/],
      ['MEMBERSHIP_NOT_INITIALIZED', /组织网络尚未就绪/],
      ['MEMBERSHIP_SIDECAR_TIMEOUT', /响应超时/],
      ['DEVICE_RECORD_MISSING', /设备密钥/],
      ['FORWARDING_UNAVAILABLE', /转发尚未就绪/],
      ['no-holder-online', /在线节点/],
      ['not-a-member', /成员同步/],
      ['unknown-space', /组织空间/],
      ['unavailable', /离线/],
      ['IDENTITY_CONFLICT', /身份.*不匹配|不一致/],
      ['IDENTITY_UNBOUND', /未绑定/],
      ['AUTHORITY_PIN_MISMATCH', /权威身份|不一致/],
      ['ORG_REQUEST_AUTHORITY_CHANGED', /权威设备已变更|最新/],
      ['AUTHORITY_UNREACHABLE', /权威设备|连接/],
      ['SERVICE_UNAVAILABLE', /离线|稍后再试/],
      ['MEMBER_REVOKED', /已.*撤销/],
      ['MEMBER_UNKNOWN', /上级组织/],
      ['ORG_ACTION_NOT_AUTHORIZED', /权限/],
      ['ORG_REQUEST_OWNER_UNSUPPORTED', /所有者名称.*成员身份/],
    ];

    for (const [code, expected] of cases) {
      const port = fakePort((method) => {
        if (method === 'org.list') return LIST_EMPTY;
        if (method === 'org.request') {
          throw new DomainError(code, `raw-${code}`, null, diagnostics('dispatched', 'org.request'));
        }
        return {};
      });
      const { user, view } = await renderLive(port);
      await openRequest();
      fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), {
        target: { value: SAMPLE_ADDRESS },
      });
      await user.click(screen.getByRole('button', { name: '申请加入' }));

      const alert = await screen.findByRole('alert');
      expect(alert, code).toHaveTextContent(expected);
      expect(alert, code).not.toHaveTextContent(`raw-${code}`);
      expect(within(alert).queryByRole('button', { name: '重试' }), code).toBeNull();
      if (code === 'MEMBER_CONFLICT') {
        expect(screen.getByLabelText(/^组织地址/, { selector: 'input' })).toHaveValue(SAMPLE_ADDRESS);
        expect(alert).toHaveTextContent('请核对登录账号，并联系组织所有者核实原成员身份。请勿在原设备上退出组织');
        expect(alert).not.toHaveTextContent(/刷新组织列表|无需重复申请|已是该组织成员/);
      }
      if (code.toLowerCase() === 'invalid-argument') {
        expect(alert).toHaveTextContent('mobe-org:v2:');
      }
      expect(screen.queryByText(/^已加入/), code).toBeNull();
      view.unmount();
    }
  });

  it.each(['missing', 'different', 'offline'] as const)('reads without repeating an unknown application when the target is %s', async reason => {
    let attempts = 0;
    const port = fakePort((method) => {
      if (method === 'org.list') {
        if (!attempts) return LIST_EMPTY;
        if (reason === 'offline') throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timed out', diagnostics('unknown', 'org.list'));
        if (reason === 'different') return { orgs: [LIST_OWNER_AND_MEMBER.orgs[1]], leftOrgs: [] };
        return LIST_EMPTY;
      }
      if (method === 'org.request') {
        attempts += 1;
        if (attempts === 1) {
          throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timed out', diagnostics('unknown', 'org.request'));
        }
        return SAMPLE_JOIN_RESULT;
      }
      return {};
    });
    const { user } = await renderLive(port);
    await openRequest();
    fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), {
      target: { value: SAMPLE_ADDRESS },
    });
    await user.click(screen.getByRole('button', { name: '申请加入' }));

    const status = await screen.findByText(ORG_COPY.requestUnknown);
    expect(status.closest('[role="status"]')).not.toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByText(/^已加入/)).toBeNull();
    expect(callsFor(port, 'org.request')).toHaveLength(1);

    await user.click(screen.getByRole('tab', { name: '用邀请链接加入' }));
    await user.click(screen.getByRole('tab', { name: '申请加入' }));
    const input = screen.getByRole('textbox', { name: '组织地址' });
    expect(input).toHaveValue(SAMPLE_ADDRESS);
    expect(screen.getByText(ORG_COPY.requestUnknown)).toBeInTheDocument();
    const recheck = screen.getByRole('button', { name: '再次查询' });
    expect(recheck).toBeEnabled();
    await user.click(input);
    await user.keyboard('{Enter}');
    expect(callsFor(port, 'org.request')).toHaveLength(1);
    const reads = callsFor(port, 'org.list').length;
    await user.click(recheck);
    expect(callsFor(port, 'org.request').map(({ params }) => params)).toEqual([{ address: SAMPLE_ADDRESS }]);
    expect(callsFor(port, 'org.list').length).toBeGreaterThan(reads);
    expect(callsFor(port, 'orgfs.members')).toHaveLength(0);
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.queryByText(/^已加入/)).toBeNull();
    expect(dialog.queryByRole('button', { name: '完成' })).toBeNull();
    expect(dialog.getByText(reason === 'offline' ? /读取组织列表失败/ : /未查到目标组织|待核实/)).toBeVisible();
    expect(recheck).toBeEnabled();
  });

  it('requires a verified seat after an unknown receipt even if the target is listed locally', async () => {
    const row = { ...LIST_OWNER_AND_MEMBER.orgs[0], org: `group-${SAMPLE_ORG_ID}` };
    let attempts = 0;
    const port = fakePort(method => {
      if (method === 'org.list') return attempts ? { orgs: [row, LIST_OWNER_AND_MEMBER.orgs[1]], leftOrgs: [] } : LIST_EMPTY;
      if (method === 'org.request') {
        attempts++;
        throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timed out', diagnostics('unknown', 'org.request'));
      }
      if (method === 'org.network') return networkResult();
      return {};
    });
    const { user } = await renderLive(port);
    await openRequestWithTimers();
    fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), { target: { value: SAMPLE_ADDRESS } });
    await user.click(screen.getByRole('button', { name: '申请加入' }));
    await user.click(await screen.findByRole('button', { name: '再次查询' }));
    expect(attempts).toBe(1);
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText(/待核实/)).toBeVisible();
    expect(dialog.queryByText(/本机组织列表显示你已加入|^已加入/)).toBeNull();
    expect(dialog.getByRole('button', { name: '再次查询' })).toBeEnabled();
    expect(callsFor(port, 'orgfs.members').every(call => call.params?.spaceId === SAMPLE_ORG_ID)).toBe(true);
  });

  it.each([true, false])('confirms only the current seat after receipt loss (list changed=%s)', async removed => {
    const row = { ...LIST_OWNER_AND_MEMBER.orgs[0], org: `group-${SAMPLE_ORG_ID}`, role: 'member' };
    let resume!: () => void;
    const waiting = new Promise<void>(resolve => { resume = resolve; });
    let withdrawn = false;
    const self = { owner: 'test@example.invalid', deviceId: 'desktop-a' };
    let attempted = false;
    const port = fakePort(method => {
      if (method === 'org.list') return attempted && !withdrawn ? { orgs: [row, LIST_OWNER_AND_MEMBER.orgs[1]], leftOrgs: [] } : LIST_EMPTY;
      if (method === 'org.request') {
        attempted = true;
        throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timed out', diagnostics('unknown', 'org.request'));
      }
      if (method === 'org.network') return {
        orgs: [row.org], directory: { [row.org]: [self] }, self, unavailableOrgs: [], dataProblems: [],
      };
      if (method === 'orgfs.members') return waiting.then(() => ({ members: [{
        space_id: SAMPLE_ORG_ID, user: 'user:' + self.owner, uidRef: 'u.ou_aaaaaaaaaaaaaaaa',
        mode: 'rw', added_by: 'user:owner', added_at: '2026-12-09T09:30:00Z',
      }] }));
      return {};
    });
    const { user } = await renderLive(port);
    await openRequestWithTimers();
    fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), { target: { value: SAMPLE_ADDRESS } });
    await user.click(screen.getByRole('button', { name: '申请加入' }));
    await user.click(await screen.findByRole('button', { name: '再次查询' }));
    const dialog = within(screen.getByRole('dialog'));
    expect(callsFor(port, 'orgfs.members')).toHaveLength(1);
    if (removed) {
      withdrawn = true;
      await act(async () => { await refreshOrgList(); });
    }
    await act(async () => { resume(); });
    expect(dialog.getByText(removed ? /待核实/ : /已核实当前成员资格，原申请结果仍未知/)).toBeVisible();
    expect(callsFor(port, 'org.request')).toHaveLength(1);
    expect(callsFor(port, 'orgfs.members').map(call => call.params.spaceId)).toEqual([SAMPLE_ORG_ID]);
    expect(dialog.queryByRole('button', { name: '申请加入' })).toBeNull();
    expect(dialog.queryByRole('button', { name: '完成' })).toBeNull();
  });

  it('stops resuming if the pending request changes identity', async () => {
    vi.useFakeTimers();
    try {
      let attempts = 0;
      const port = fakePort(method => {
        if (method === 'org.list') return LIST_EMPTY;
        if (method === 'org.request') {
          attempts++;
          throw new DomainError('REQUEST_PENDING', 'pending',
            { requestId: attempts === 1 ? 'AgICAgICAgICAgICAgICAg' : 'AwMDAwMDAwMDAwMDAwMDAw', retryAfterMs: 5000 },
            diagnostics('dispatched', 'org.request'));
        }
        return {};
      });
      await renderLive(port);
      await openRequestWithTimers();
      fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), { target: { value: SAMPLE_ADDRESS } });
      await act(async () => fireEvent.click(screen.getByRole('button', { name: '申请加入' })));
      for (let index = 0; index < 2; index++) {
        await act(async () => vi.advanceTimersByTime(5100));
        await act(async () => fireEvent.click(screen.getByRole('button', { name: '再次查询' })));
      }
      expect(attempts).toBe(2);
      expect(screen.getByText(/待核实/)).toBeVisible();
      expect(screen.queryByRole('button', { name: '申请加入' })).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('MAJOR-1 & MINOR-1: disables primary submit and blocks Enter during REQUEST_PENDING wait without zero-frame flash', async () => {
    vi.useFakeTimers();
    try {
      const port = fakePort((method) => {
        if (method === 'org.list') return LIST_EMPTY;
        if (method === 'org.request') {
          throw new DomainError(
            'REQUEST_PENDING',
            'awaiting authority reply',
            { requestId: 'req-lock', retryAfterMs: 5000 },
            diagnostics('dispatched', 'org.request'),
          );
        }
        return {};
      });
      await renderLive(port);

      await openRequestWithTimers();

      const input = screen.getByLabelText(/^组织地址/, { selector: 'input' });
      const submitBtn = screen.getByRole('button', { name: '申请加入' });
      await act(async () => {
        fireEvent.change(input, { target: { value: SAMPLE_ADDRESS } });
      });
      await act(async () => {
        fireEvent.click(submitBtn);
        await Promise.resolve();
      });

      expect(screen.getByText('申请已提交，等待组织处理')).toBeInTheDocument();
      expect(input).toBeEnabled();
      expect(submitBtn).toBeDisabled();
      expect(screen.getByRole('button', { name: '再次查询' })).toBeDisabled();

      await act(async () => {
        fireEvent.submit(input.closest('form') as HTMLFormElement);
        await Promise.resolve();
      });
      expect(callsFor(port, 'org.request')).toHaveLength(1);

      await act(async () => {
        fireEvent.change(input, { target: { value: `${SAMPLE_ADDRESS}X` } });
      });
      expect(submitBtn).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('MAJOR-2: renders ORG_ACTOR_TIMEOUT from org.request as unknown warning status instead of failure alert', async () => {
    const port = fakePort((method) => {
      if (method === 'org.list') return LIST_EMPTY;
      if (method === 'org.request') {
        throw new DomainError(
          'ORG_ACTOR_TIMEOUT',
          'The organization actor did not finish within the wait budget.',
          null,
          diagnostics('dispatched', 'org.request'),
        );
      }
      return {};
    });
    const { user } = await renderLive(port);
    await openRequest();
    fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), {
      target: { value: SAMPLE_ADDRESS },
    });
    await user.click(screen.getByRole('button', { name: '申请加入' }));

    const status = await screen.findByText(/超时.*结果未知/);
    expect(status.closest('[role="status"]')).not.toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByText(/申请未完成/)).toBeNull();
    expect(screen.queryByText(/^已加入/)).toBeNull();
  });

  it('MINOR-2: cleans up countdown timers and ignores in-flight org.request response on unmount', async () => {
    vi.useFakeTimers();
    try {
      let resolveReq!: (value: unknown) => void;
      const port = fakePort((method) => {
        if (method === 'org.list') return LIST_EMPTY;
        if (method === 'org.request') {
          return new Promise((resolve) => {
            resolveReq = resolve;
          });
        }
        return {};
      });
      const { view } = await renderLive(port);

      await openRequestWithTimers();
      await act(async () => {
        fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), {
          target: { value: SAMPLE_ADDRESS },
        });
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '申请加入' }));
      });

      view.unmount();
      await act(async () => {
        resolveReq(SAMPLE_JOIN_RESULT);
        await Promise.resolve();
      });
      await vi.advanceTimersByTimeAsync(0);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('MINOR-1: useCountdown returns positive remaining ms on the very first render when targetMs changes from null to future', () => {
    vi.useFakeTimers();
    try {
      const seen: number[] = [];
      function Probe({ target }: { readonly target: number | null }) {
        const value = useCountdown(target);
        seen.push(value);
        return <output>{value}</output>;
      }
      const { rerender } = render(<Probe target={null} />);
      expect(seen.at(-1)).toBe(0);
      seen.length = 0;

      const future = Date.now() + 5000;
      rerender(<Probe target={future} />);
      expect(seen[0]).toBeGreaterThan(0);
      expect(seen.includes(0)).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it('NIT-R2: unmounting during active REQUEST_PENDING countdown clears scheduled timers from >0 to 0', async () => {
    vi.useFakeTimers();
    try {
      const port = fakePort((method) => {
        if (method === 'org.list') return LIST_EMPTY;
        if (method === 'org.request') {
          throw new DomainError(
            'REQUEST_PENDING',
            'awaiting authority reply',
            { requestId: 'req-unmount', retryAfterMs: 5000 },
            diagnostics('dispatched', 'org.request'),
          );
        }
        return {};
      });
      const { view } = await renderLive(port);

      await openRequestWithTimers();
      await act(async () => {
        fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), {
          target: { value: SAMPLE_ADDRESS },
        });
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '申请加入' }));
        await Promise.resolve();
      });

      expect(screen.getByText('申请已提交，等待组织处理')).toBeInTheDocument();
      expect(vi.getTimerCount()).toBeGreaterThan(0);

      view.unmount();
      await vi.advanceTimersByTimeAsync(0);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
});
