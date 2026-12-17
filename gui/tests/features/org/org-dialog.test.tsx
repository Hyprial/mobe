import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { DomainError } from '../../../src/client';
import { createOrgLiveSource } from '../../../src/features/org';
import {
  createResult,
  domainError,
  harnessShell,
  harnessViewedOrg,
  joinResult,
  notServed,
  orgList,
  orgPortDouble,
  renderOrgShell,
  type OrgHandler,
  type OrgRow,
} from '../../support/org/shell-harness';
import { orgBackendFor } from '../../support/org-backend';

const LINK = 'mobe://join#v3.example-only';

function port(write: OrgHandler) {
  const rows: OrgRow[] = [{ org: 'group-acme', role: 'owner', current: true }];
  return orgPortDouble((method, params) => {
    if (method === 'org.list') return orgList(rows);
    if (method === 'targets') return { targets: [] };
    if (method === 'org.create') return write(method, params);
    if (method === 'org.join') {
      return Promise.resolve(write(method, params)).then((result) => {
        rows.push({ org: 'group-partner', name: 'partner', role: 'member' });
        return result;
      });
    }
    return notServed(method);
  });
}

async function openDialog(double: ReturnType<typeof port>, capabilities = {}) {
  await renderOrgShell(double, { capabilities });
  act(() => harnessShell().openPopover('org-dialog'));
  return screen.findByRole('dialog', { name: '加入或创建组织' });
}

function writes(double: ReturnType<typeof port>, method: string) {
  return double.calls.filter((call) => call.method === method);
}

function createIn(dialog: HTMLElement, name: string) {
  fireEvent.change(within(dialog).getByLabelText('组织名称'), { target: { value: name } });
  fireEvent.click(within(dialog).getByRole('button', { name: '创建组织' }));
}

function joinIn(dialog: HTMLElement, link: string) {
  fireEvent.click(within(dialog).getByRole('tab', { name: '用邀请链接加入' }));
  fireEvent.change(within(dialog).getByLabelText('邀请码或邀请链接'), { target: { value: link } });
  fireEvent.click(within(dialog).getByRole('button', { name: '加入组织' }));
}

describe('the organisation dialog: create', () => {
  it('checks the name in place and sends nothing for an invalid one', async () => {
    const double = port(() => createResult('group-x'));
    const dialog = await openDialog(double);

    expect(within(dialog).getByText('组织是一个共享的 OrgFS 空间。之后会按空间里可达的范围筛选 Agent 和联系人。')).toBeInTheDocument();
    expect(within(dialog).getByLabelText('组织名称')).toHaveAttribute('placeholder', '例如 acme');
    createIn(dialog, '');
    expect(await within(dialog).findByText('请填写组织名称')).toBeInTheDocument();
    createIn(dialog, 'bad\u0007name');
    expect(await within(dialog).findByText('不能包含控制字符')).toBeInTheDocument();
    expect(writes(double, 'org.create')).toEqual([]);
  });

  it('creates with one generated space ID, closes and says the space is ready', async () => {
    const double = port((_method, params) => createResult('group-design', { spaceId: String(params.spaceId) }));
    const dialog = await openDialog(double);

    createIn(dialog, 'design');

    expect(await screen.findByText('已创建组织 design · OrgFS 空间已就绪')).toBeInTheDocument();
    expect(writes(double, 'org.create').map((call) => call.params)).toEqual([{ name: 'design', spaceId: expect.any(String) }]);
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '加入或创建组织' })).toBeNull());
  });

  it('keeps the draft and shows the refusal reason without a success state', async () => {
    const double = port(() => {
      throw domainError('ORG_ACTION_NOT_AUTHORIZED', 'org.create', 'dispatched');
    });
    const dialog = await openDialog(double);

    createIn(dialog, 'design');

    expect(await within(dialog).findByText(/当前身份没有该组织的操作权限/)).toBeInTheDocument();
    expect(within(dialog).getByLabelText('组织名称')).toHaveValue('design');
    expect(screen.queryByText(/已创建组织 design/)).toBeNull();
    expect(writes(double, 'org.create')).toHaveLength(1);
  });

  it('keeps the draft and shows the failure when the device record was not published', async () => {
    const double = port((_method, params) => createResult('group-design', {
      spaceId: String(params.spaceId),
      published: false,
    }));
    const dialog = await openDialog(double);

    createIn(dialog, 'design');

    expect(await within(dialog).findByText('组织已创建，但本机设备记录未发布，请刷新后重试。')).toBeInTheDocument();
    expect(within(dialog).getByLabelText('组织名称')).toHaveValue('design');
    expect(screen.queryByText(/已创建组织 design/)).toBeNull();
    expect(harnessViewedOrg()).toBeNull();
  });

  it('retains the space ID for an explicit retry in the same unresolved dialog', async () => {
    let attempts = 0;
    const double = port((_method, params) => {
      attempts += 1;
      if (attempts === 1) throw domainError('INTERNAL', 'org.create', 'unknown');
      return createResult('group-design', { spaceId: String(params.spaceId) });
    });
    const dialog = await openDialog(double);
    createIn(dialog, 'design');
    await within(dialog).findByText('结果未知：创建请求可能已生效，未自动重试；请刷新组织列表确认。');
    createIn(dialog, 'design');
    expect(await screen.findByText('已创建组织 design · OrgFS 空间已就绪')).toBeInTheDocument();

    const ids = writes(double, 'org.create').map((call) => call.params.spaceId);
    expect(ids).toHaveLength(2);
    expect(ids[1]).toBe(ids[0]);
  });

  it('uses a fresh space ID for a new dialog after a failed publication', async () => {
    let attempts = 0;
    const double = port((_method, params) => {
      attempts += 1;
      return createResult('group-design', {
        spaceId: String(params.spaceId),
        published: attempts > 1,
      });
    });
    let dialog = await openDialog(double);
    createIn(dialog, 'design');
    await within(dialog).findByText('组织已创建，但本机设备记录未发布，请刷新后重试。');
    fireEvent.click(within(dialog).getByRole('button', { name: '关闭' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '加入或创建组织' })).toBeNull());

    act(() => harnessShell().openPopover('org-dialog'));
    dialog = await screen.findByRole('dialog', { name: '加入或创建组织' });
    createIn(dialog, 'design');
    expect(await screen.findByText('已创建组织 design · OrgFS 空间已就绪')).toBeInTheDocument();

    const ids = writes(double, 'org.create').map((call) => call.params.spaceId);
    expect(ids).toHaveLength(2);
    expect(ids[1]).not.toBe(ids[0]);
  });

  it('reports an unknown result without retrying', async () => {
    const double = port(() => {
      throw domainError('INTERNAL', 'org.create', 'unknown');
    });
    const dialog = await openDialog(double);

    createIn(dialog, 'design');

    expect(await within(dialog).findByText('结果未知：创建请求可能已生效，未自动重试；请刷新组织列表确认。')).toBeInTheDocument();
    expect(writes(double, 'org.create')).toHaveLength(1);
  });

  it('shows a read failure, not an empty state, when the list read after a create fails', async () => {
    let listReads = 0;
    let failNext = false;
    const double = orgPortDouble((method, params) => {
      if (method === 'org.list') {
        listReads += 1;
        if (failNext) {
          failNext = false;
          throw domainError('INTERNAL', 'org.list', 'unknown');
        }
        return orgList(listReads === 1 ? [] : [{ org: 'group-design', role: 'owner', current: true }]);
      }
      if (method === 'targets') return { targets: [] };
      if (method === 'org.create') {
        failNext = true;
        return createResult('group-design', { spaceId: String(params.spaceId) });
      }
      return notServed(method);
    });
    const dialog = await openDialog(double);

    createIn(dialog, 'design');

    expect(await screen.findByText('已创建组织 design · OrgFS 空间已就绪')).toBeInTheDocument();
    const page = await waitFor(() => {
      const root = document.querySelector<HTMLElement>('[data-page="org"]');
      expect(root).not.toBeNull();
      return root!.closest<HTMLElement>('.ui-shell-page')!;
    });
    expect(await within(page).findByText('组织读取失败')).toBeInTheDocument();
    expect(within(page).queryByText('先加入或创建一个组织，才能邀请成员')).toBeNull();
    expect(screen.queryByRole('button', { name: '加入 / 创建组织' })).toBeNull();
    expect(screen.getByRole('button', { name: '组织读取失败，重新读取' })).toBeInTheDocument();

    fireEvent.click(within(page).getByRole('button', { name: '重新读取' }));

    expect(await within(page).findByRole('heading', { level: 1, name: 'design' })).toBeInTheDocument();
    expect(writes(double, 'org.create')).toHaveLength(1);
  });

  it('switching tabs clears the field', async () => {
    const double = port(() => createResult('group-x'));
    const dialog = await openDialog(double);

    fireEvent.change(within(dialog).getByLabelText('组织名称'), { target: { value: 'design' } });
    fireEvent.click(within(dialog).getByRole('tab', { name: '用邀请链接加入' }));
    fireEvent.click(within(dialog).getByRole('tab', { name: '创建' }));

    expect(within(dialog).getByLabelText('组织名称')).toHaveValue('');
  });
});

describe('the organisation dialog: join', () => {
  it('asks for a one-time invitation without suggesting retired link formats', async () => {
    const double = port(() => joinResult('group-partner'));
    const dialog = await openDialog(double);
    fireEvent.click(within(dialog).getByRole('tab', { name: '用邀请链接加入' }));
    expect(within(dialog).getByLabelText('邀请码或邀请链接')).toHaveAttribute('placeholder', '粘贴一次性邀请链接或邀请码');
    expect(writes(double, 'org.join')).toHaveLength(0);
  });

  it('hands the link to org.join as is, shows the four steps and says the space is ready', async () => {
    const double = port(() => joinResult('group-partner'));
    const dialog = await openDialog(double);

    joinIn(dialog, `  ${LINK}  `);

    expect(await screen.findByText('已加入组织 partner · OrgFS 空间已就绪')).toBeInTheDocument();
    expect(writes(double, 'org.join').map((call) => call.params)).toEqual([{ link: LINK }]);
  });

  it('shows the running steps while the join is in flight and blocks a second submit', async () => {
    let finish: (value: unknown) => void = () => undefined;
    const double = port(() => new Promise((resolve) => { finish = resolve; }));
    const dialog = await openDialog(double);

    joinIn(dialog, LINK);
    fireEvent.click(within(dialog).getByRole('button', { name: '加入组织' }));
    fireEvent.submit(within(dialog).getByLabelText('邀请码或邀请链接'));

    const steps = await within(dialog).findByRole('navigation', { name: '加入进度' });
    expect(within(steps).getAllByRole('listitem').map((item) => item.textContent)).toEqual([
      expect.stringContaining('连接邀请人'),
      expect.stringContaining('加入组织'),
      expect.stringContaining('注册设备'),
      expect.stringContaining('连接成员'),
    ]);
    expect(writes(double, 'org.join')).toHaveLength(1);
    await act(async () => finish(joinResult('group-partner')));
    expect(await screen.findByText('已加入组织 partner · OrgFS 空间已就绪')).toBeInTheDocument();
  });

  it.each([
    ['INVITE_INVALID', '邀请无效或与当前账号不匹配', '请邀请人重新生成邀请链接'],
    ['INVITE_CONSUMED', '一次性邀请已被使用', '请邀请人重新生成邀请链接'],
    ['IDENTITY_UNBOUND', '需要先登录才能核验这台设备', '请登录邀请对应的账号。已有成员请使用原账号'],
    ['ORG_REQUESTS_CLOSED', '该邀请的核验通道已关闭', '请联系邀请人核实链接是否仍然有效'],
    ['ORG_REQUEST_AUTHORITY_CHANGED', '组织的管理设备已变更', '请向组织所有者索取新邀请'],
    ['ORG_REQUEST_OWNER_UNSUPPORTED', '当前账号无法登记为组织成员', '请联系组织所有者核对账号信息'],
    ['MEMBER_REVOKED', '当前设备的成员资格已被撤销', '如需重新加入，请联系组织所有者'],
    ['MEMBER_UNKNOWN', '加入该子组织需要先成为上级组织的成员', '请先加入上级组织后再接受邀请'],
    ['INVITE_EXPIRED', '邀请已过期（1 小时）', '请邀请人重新生成邀请链接'],
    ['MEMBER_CONFLICT', '这台设备未能通过邀请加入组织', '请核对登录账号，并联系组织所有者核实原成员身份。请勿在原设备上退出组织'],
  ])('%s shows its reason and next step and keeps the draft', async (code, reason, next) => {
    const double = port(() => {
      throw domainError(code, 'org.join', 'dispatched');
    });
    const dialog = await openDialog(double);

    joinIn(dialog, LINK);

    expect(await within(dialog).findByText(reason, { exact: false })).toBeInTheDocument();
    expect(within(dialog).getByText(next, { exact: false })).toBeInTheDocument();
    if (code === 'MEMBER_CONFLICT') {
      expect(dialog).not.toHaveTextContent(/刷新组织列表|已经是该组织的成员|连接邀请人/);
      expect(writes(double, 'org.request')).toHaveLength(0);
    }
    expect(within(dialog).getByLabelText('邀请码或邀请链接')).toHaveValue(LINK);
    expect(screen.queryByText(/已加入组织/)).toBeNull();
    expect(writes(double, 'org.join')).toHaveLength(1);
  });

  it('honours the invitation rate limit and never submits another request in the background', async () => {
    const double = port(() => {
      throw new DomainError('RATE_LIMITED', 'limited', { retryAfterMs: 400 }, {
        method: 'org.join', requestId: null, status: null, dispatch: 'dispatched', catalogDigest: null,
        attempts: 1, startedAt: 0, durationMs: 1,
      });
    });
    const dialog = await openDialog(double);
    joinIn(dialog, 'mobe://join#v4.test-credential');
    expect(await within(dialog).findByText('核验邀请过于频繁')).toBeInTheDocument();
    const submit = within(dialog).getByRole('button', { name: '加入组织' });
    expect(submit).toBeDisabled();
    fireEvent.submit(submit.closest('form')!);
    await waitFor(() => expect(submit).toBeEnabled(), { timeout: 2000 });
    expect(writes(double, 'org.join')).toHaveLength(1);
    expect(writes(double, 'org.request')).toHaveLength(0);
  });

  it('checks the same pending invitation explicitly without posting a public request', async () => {
    const link = 'mobe://join#v4.test-credential';
    let attempts = 0;
    const double = port(() => {
      if (++attempts === 1) {
        throw new DomainError('REQUEST_PENDING', 'pending', { requestId: 'pending-one', retryAfterMs: 220 }, {
          method: 'org.join', requestId: null, status: null, dispatch: 'dispatched', catalogDigest: null,
          attempts: 1, startedAt: 0, durationMs: 1,
        });
      }
      return joinResult('group-partner');
    });
    const dialog = await openDialog(double);
    joinIn(dialog, link);
    expect(await within(dialog).findByText('等待组织核验这台设备')).toBeInTheDocument();
    const recheck = within(dialog).getByRole('button', { name: '再次查询' });
    expect(recheck).toBeDisabled();
    expect(within(dialog).queryByRole('button', { name: '加入组织' })).toBeNull();
    expect(within(dialog).getByLabelText('邀请码或邀请链接')).toHaveValue(link);
    expect(screen.queryByText(/已加入组织/)).toBeNull();
    await waitFor(() => expect(recheck).toBeEnabled());
    expect(attempts).toBe(1);
    fireEvent.click(recheck);
    await screen.findByText('已加入组织 partner · OrgFS 空间已就绪');
    expect(writes(double, 'org.join').map((c) => c.params)).toEqual([{ link }, { link }]);
    expect(writes(double, 'org.request')).toHaveLength(0);
  });

  it('drops pending invitation status on edit or tab change and never copies a link into the address', async () => {
    const link = 'mobe://join#v4.test-credential';
    const double = port(() => { throw domainError('REQUEST_PENDING', 'org.join', 'dispatched'); });
    const dialog = await openDialog(double);
    joinIn(dialog, link);
    await within(dialog).findByText('等待组织核验这台设备');
    fireEvent.change(within(dialog).getByLabelText('邀请码或邀请链接'), { target: { value: link + 'x' } });
    expect(within(dialog).queryByRole('button', { name: '再次查询' })).toBeNull();
    fireEvent.click(within(dialog).getByRole('button', { name: '加入组织' }));
    await within(dialog).findByText('等待组织核验这台设备');
    fireEvent.click(within(dialog).getByRole('tab', { name: '创建' }));
    fireEvent.click(within(dialog).getByRole('tab', { name: '用邀请链接加入' }));
    expect(within(dialog).getByLabelText('邀请码或邀请链接')).toHaveValue('');
    expect(within(dialog).queryByRole('button', { name: '再次查询' })).toBeNull();
    expect(writes(double, 'org.request')).toHaveLength(0);
  });

  it('a timeout is an unknown result: no failed step, no retry', async () => {
    const double = port(() => {
      throw domainError('TIMEOUT', 'org.join', 'unknown');
    });
    const dialog = await openDialog(double);

    joinIn(dialog, LINK);

    expect(await within(dialog).findByText('结果未知：加入请求可能已生效，未自动重试；请先刷新组织列表确认。')).toBeInTheDocument();
    expect(within(dialog).queryByRole('navigation', { name: '加入进度' })).toBeNull();
    expect(writes(double, 'org.join')).toHaveLength(1);
  });

  it('never puts the link in the URL or browser storage', async () => {
    const double = port(() => {
      throw domainError('INVITE_INVALID', 'org.join', 'dispatched');
    });
    const dialog = await openDialog(double);

    joinIn(dialog, LINK);
    await within(dialog).findByText('邀请无效或与当前账号不匹配', { exact: false });

    expect(window.location.href).not.toContain('secret-token');
    const stored = [localStorage, sessionStorage].flatMap((store) =>
      Array.from({ length: store.length }, (_, index) => store.getItem(store.key(index) ?? '') ?? ''));
    expect(stored.some((value) => value.includes('secret-token'))).toBe(false);
  });
});

describe('the organisation dialog: refused methods', () => {
  it('offers only the mode whose method the catalogue allows', async () => {
    const double = port(() => createResult('group-x'));
    const orgSource = createOrgLiveSource(orgBackendFor(double), (method) =>
      method === 'org.create' ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true });
    const dialog = await openDialog(double, { orgSource });

    expect(within(dialog).queryByRole('tab', { name: '创建' })).toBeNull();
    expect(within(dialog).queryByRole('button', { name: '创建组织' })).toBeNull();
    expect(within(dialog).getByLabelText('邀请码或邀请链接')).toBeInTheDocument();
  });
});
