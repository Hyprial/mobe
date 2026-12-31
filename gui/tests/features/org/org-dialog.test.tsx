import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { authenticatedTestActions } from '../../support/demo-baseline';
import { DomainError } from '../../../src/client';
import {
  createOrgLiveSource, OrgDialogScreen, OrgDomainProvider, type OrgDomainSource, type OrgEntryShell,
} from '../../../src/features/org';
import {
  CREATE_TO_REPEAT,
  createResult,
  createToRepeat,
  domainError,
  harnessShell,
  harnessViewedOrg,
  joinResult,
  JOIN_SPACE_ID,
  notServed,
  orgList,
  orgPortDouble,
  quotedButton,
  renderOrgShell,
  type OrgHandler,
  type OrgRow,
} from '../../support/org/shell-harness';
import { orgBackendFor } from '../../support/org-backend';

const LINK = 'mobe://join#v3.example-only';

const target = (spaceId = JOIN_SPACE_ID) => ({
  name: 'partner', spaceId, expiresAtMs: Date.now() + 60_000, operationId: 'test-operation',
});
const key = 'group-' + JOIN_SPACE_ID;

function port(write: OrgHandler, preview: OrgHandler = () => target()) {
  const rows: OrgRow[] = [{ org: 'group-acme', role: 'owner', current: true }];
  return orgPortDouble((method, params) => {
    if (method === 'org.list') return orgList(rows);
    if (method === 'targets') return { targets: [] };
    if (method === 'org.create') return write(method, params);
    if (method === 'org.join.preview') return preview(method, params);
    if (method === 'org.join.confirm' || method === 'org.join') {
      return Promise.resolve(write(method, params)).then((result) => {
        rows.push({ org: key, name: 'partner', role: 'member', spaceId: JOIN_SPACE_ID });
        return result;
      });
    }
    return notServed(method);
  });
}

async function openDialog(double: ReturnType<typeof port>, capabilities = {}, entry: 'org-dialog' | 'org-request-dialog' = 'org-dialog') {
  await renderOrgShell(double, { capabilities });
  act(() => harnessShell().openPopover(entry));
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
  fireEvent.click(within(dialog).getByRole('button', { name: '核对组织' }));
}

async function savedAfterTabChange(double: ReturnType<typeof port>) {
  const dialog = await openDialog(double);
  const text = CREATE_TO_REPEAT.saved.text('创建组织');
  createIn(dialog, 'design');
  await within(dialog).findByText(text);
  fireEvent.click(within(dialog).getByRole('tab', { name: '用邀请链接加入' }));
  fireEvent.click(within(dialog).getByRole('tab', { name: '创建' }));
  return { dialog, text };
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

  it.each(['saved', 'unknown'] as const)('asks for a second press when the save is %s, and that press finishes the same organisation', async (state) => {
    let attempts = 0;
    const double = port((_method, params) => {
      attempts += 1;
      if (attempts === 1) throw createToRepeat(state);
      return createResult('group-design', { spaceId: String(params.spaceId) });
    });
    const dialog = await openDialog(double);
    createIn(dialog, 'design');

    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveClass('ui-notice--warning');
    expect(alert.textContent).toBe(CREATE_TO_REPEAT[state].text('创建组织') + CREATE_TO_REPEAT[state].cause);
    expect(within(dialog).getByLabelText('组织名称')).toHaveValue('design');
    const button = quotedButton(dialog, alert);
    expect(button).toHaveAttribute('type', 'submit');
    await waitFor(() => expect(button).toBeEnabled());
    expect(writes(double, 'org.create')).toHaveLength(1);

    fireEvent.click(button);
    expect(await screen.findByText('已创建组织 design · OrgFS 空间已就绪')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '加入或创建组织' })).toBeNull());
    const sent = writes(double, 'org.create').map((call) => call.params);
    expect(sent).toEqual([{ name: 'design', spaceId: expect.any(String) }, sent[0]]);
  });

  it.each(['saved', 'unknown'] as const)('shows the %s text only while the next press repeats that organisation', async (state) => {
    const text = CREATE_TO_REPEAT[state].text('创建组织');
    const double = port(() => { throw createToRepeat(state); });
    const dialog = await openDialog(double);
    const rename = (value: string) => fireEvent.change(within(dialog).getByLabelText('组织名称'), { target: { value } });
    const press = () => fireEvent.click(within(dialog).getByRole('button', { name: '创建组织' }));
    createIn(dialog, 'design');
    await within(dialog).findByText(text);

    rename('design two');
    expect(within(dialog).queryByRole('alert')).toBeNull();
    rename('design ');
    expect(within(dialog).getByText(text)).toBeInTheDocument();
    press();
    await waitFor(() => expect(writes(double, 'org.create')).toHaveLength(2));
    await within(dialog).findByText(text);

    rename('design two');
    press();
    await waitFor(() => expect(writes(double, 'org.create')).toHaveLength(3));
    await within(dialog).findByText(text);
    const sent = writes(double, 'org.create').map((call) => call.params);
    expect(sent[1]).toEqual(sent[0]);
    expect(sent[2]?.name).toBe('design two');
    expect(sent[2]?.spaceId).not.toBe(sent[0]?.spaceId);

    fireEvent.click(within(dialog).getByRole('tab', { name: '用邀请链接加入' }));
    fireEvent.click(within(dialog).getByRole('tab', { name: '创建' }));
    expect(within(dialog).queryByRole('alert')).toBeNull();
  });

  it('keeps the saved space ID over a tab change in the same open dialog', async () => {
    let attempts = 0;
    const double = port((_method, params) => {
      attempts += 1;
      if (attempts <= 2) throw createToRepeat('saved');
      return createResult('group-design', { spaceId: String(params.spaceId) });
    });
    const { dialog, text } = await savedAfterTabChange(double);
    expect(within(dialog).queryByRole('alert')).toBeNull();
    expect(within(dialog).getByLabelText('组织名称')).toHaveValue('');

    createIn(dialog, 'design');
    await within(dialog).findByText(text);
    createIn(dialog, 'design');
    expect(await screen.findByText('已创建组织 design · OrgFS 空间已就绪')).toBeInTheDocument();

    const sent = writes(double, 'org.create').map((call) => call.params);
    expect(sent).toEqual([sent[0], sent[0], sent[0]]);
  });

  it('gives another name a new space ID after a tab change', async () => {
    const double = port(() => { throw createToRepeat('saved'); });
    const { dialog, text } = await savedAfterTabChange(double);
    createIn(dialog, 'design two');
    await within(dialog).findByText(text);
    const sent = writes(double, 'org.create').map((call) => call.params);
    expect(sent).toHaveLength(2);
    expect(sent[1]?.name).toBe('design two');
    expect(sent[1]?.spaceId).not.toBe(sent[0]?.spaceId);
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
  it('never redeems an invitation on the first form submission', async () => {
    const double = port(() => joinResult('group-partner'));
    const dialog = await openDialog(double);
    fireEvent.click(within(dialog).getByRole('tab', { name: '用邀请链接加入' }));
    const field = within(dialog).getByLabelText('邀请码或邀请链接');
    fireEvent.change(field, { target: { value: 'test-input' } });
    await act(async () => { fireEvent.submit(field); });
    expect(writes(double, 'org.join').length).toBe(0);
    expect(writes(double, 'org.join.confirm').length).toBe(0);
  });

  it('asks for a one-time invitation without suggesting retired link formats', async () => {
    const double = port(() => joinResult('group-partner'));
    const dialog = await openDialog(double);
    fireEvent.click(within(dialog).getByRole('tab', { name: '用邀请链接加入' }));
    expect(within(dialog).getByLabelText('邀请码或邀请链接')).toHaveAttribute('placeholder', '粘贴一次性邀请链接或邀请码');
    expect(writes(double, 'org.join')).toHaveLength(0);
  });

  it.each([LINK, 'mobe://join/#v3.example-only', '"mobe://join//#v3.example-only"', '  "mobe-invite:v3:example-only"  ', "'v3.example-only'"])(
    'explains the device-only invitation before consent and never applies on cancel (%s)', async link => {
      const double = port(() => joinResult(key));
      const dialog = await openDialog(double);
      joinIn(dialog, link);
      const confirm = await within(dialog).findByRole('button', { name: '确认加入' });
      const note = within(dialog).getByText(/只登记设备/);
      expect(note).toHaveTextContent('私聊');
      expect(note).toHaveTextContent('账号核验邀请');
      expect(note).toHaveTextContent('组织地址「申请加入」');
      expect(note).not.toHaveTextContent('example-only');
      expect(confirm).toHaveAccessibleDescription(/只登记设备/);
      fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
      await waitFor(() => expect(dialog).not.toBeInTheDocument());
      for (const method of ['org.join', 'org.join.confirm', 'org.request']) expect(writes(double, method)).toHaveLength(0);
    },
  );

  it('offers no address request when that capability is unavailable', async () => {
    const double = port(() => joinResult(key));
    const orgSource = createOrgLiveSource(orgBackendFor(double), method => ({ available: method !== 'org.request' }));
    const dialog = await openDialog(double, { orgSource });
    joinIn(dialog, LINK);
    const note = await within(dialog).findByText(/只登记设备/);
    expect(within(dialog).queryByRole('tab', { name: '申请加入' })).toBeNull();
    expect(note).toHaveTextContent('账号核验邀请');
    expect(note).not.toHaveTextContent('申请加入');
  });

  it.each([
    { owner: 'first@example.invalid', username: undefined, expected: 'first@example.invalid', entry: 'org-dialog' },
    { owner: 'account-ref', username: 'second', expected: 'second', entry: 'org-request-dialog' },
  ] as const)('shows the account $expected with the target and cancels without joining', async ({ owner, username, expected, entry }) => {
    const double = port(notServed);
    const getAccountState = vi.fn(async () => ({
      account: { status: 'authenticated' as const, owner, username },
      device: { status: 'ready' as const },
    }));
    const dialog = await openDialog(double, { account: { ...authenticatedTestActions(), getAccountState } }, entry);
    joinIn(dialog, LINK);
    const heading = await within(dialog).findByRole('heading', { name: /核对组织 partner/ });
    expect(heading).toHaveTextContent(`当前账号 ${expected}`);
    expect(heading).toHaveTextContent(JOIN_SPACE_ID);
    expect(getAccountState).toHaveBeenCalledTimes(1);
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    await waitFor(() => expect(dialog).not.toBeInTheDocument());
    expect(writes(double, 'org.join.preview')).toHaveLength(1);
    for (const method of ['org.join', 'org.join.confirm', 'org.request']) expect(writes(double, method)).toHaveLength(0);
  });

  it('does not proceed when the current account cannot be identified', async () => {
    const double = port(notServed);
    const dialog = await openDialog(double, { account: {
      ...authenticatedTestActions(),
      getAccountState: async () => ({ account: { status: 'authenticated' }, device: { status: 'ready' } }),
    } });
    joinIn(dialog, LINK);
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('无法核对当前账号');
    expect(within(dialog).queryByRole('button', { name: '确认加入' })).toBeNull();
    expect(writes(double, 'org.join.preview')).toHaveLength(0);
    expect(writes(double, 'org.join.confirm')).toHaveLength(0);
  });

  it.each([LINK, 'v4.example'])('refuses an invitation with an expired login on a ready device (%s)', async link => {
    const double = port(() => joinResult(key));
    const dialog = await openDialog(double, { account: {
      ...authenticatedTestActions(),
      getAccountState: async () => ({
        account: { status: 'authenticated', owner: 'first', loginExpired: true }, device: { status: 'ready' },
      }),
    } });
    if (link === LINK) joinIn(dialog, link);
    else fireEvent.submit(verifiedInput(dialog, link));
    await act(async () => {});
    expect(double.calls.filter(call => call.method.startsWith('org.join'))).toEqual([]);
    expect(within(dialog).queryByRole('button', { name: '确认加入' })).toBeNull();
  });

  it('focuses the verified target and never confirms on implicit submission', async () => {
    const double = port(() => joinResult(key));
    const dialog = await openDialog(double);
    joinIn(dialog, LINK);
    const heading = await within(dialog).findByRole('heading', { name: /核对组织 partner/ });
    await waitFor(() => expect(heading).toHaveFocus());
    expect(heading).toHaveTextContent(JOIN_SPACE_ID);
    fireEvent.keyDown(heading, { key: 'Enter' });
    fireEvent.submit(within(dialog).getByLabelText('邀请码或邀请链接'));
    expect(writes(double, 'org.join.preview')).toHaveLength(1);
    expect(writes(double, 'org.join.confirm')).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    await waitFor(() => expect(dialog).not.toBeInTheDocument());
    expect(writes(double, 'org.join')).toHaveLength(0);
    expect(writes(double, 'org.join.confirm')).toHaveLength(0);
    expect(harnessViewedOrg()).toBeNull();
  });

  it('confirms only the operation once and shows the running steps', async () => {
    let finish: (value: unknown) => void = () => undefined;
    const double = port(() => new Promise((resolve) => { finish = resolve; }));
    const dialog = await openDialog(double);
    joinIn(dialog, LINK);
    const confirm = await within(dialog).findByRole('button', { name: '确认加入' });
    act(() => { confirm.click(); confirm.click(); });
    const steps = await within(dialog).findByRole('navigation', { name: '加入进度' });
    expect(within(steps).getAllByRole('listitem')).toHaveLength(4);
    expect(writes(double, 'org.join.confirm').map((call) => call.params)).toEqual([{ operationId: 'test-operation' }]);
    expect(writes(double, 'org.join')).toHaveLength(0);
    await act(async () => finish(joinResult(key)));
    expect(await screen.findByText('已加入组织 partner · OrgFS 空间已就绪')).toBeInTheDocument();
  });

  it('ignores an earlier reply even for matching display names, and clears the target on edit', async () => {
    let finish: (value: unknown) => void = () => undefined;
    let count = 0;
    const double = port(() => joinResult(key), () => ++count === 1 ?
      new Promise((resolve) => { finish = resolve; }) : target());
    const dialog = await openDialog(double);
    joinIn(dialog, LINK);
    const field = within(dialog).getByLabelText('邀请码或邀请链接');
    fireEvent.change(field, { target: { value: 'new-input' } });
    fireEvent.submit(field);
    await within(dialog).findByText(JOIN_SPACE_ID);
    const other = '33333333-3333-4333-8333-333333333333';
    await act(async () => finish(target(other)));
    expect(within(dialog).queryByText(other)).toBeNull();
    expect(within(dialog).getByText(JOIN_SPACE_ID)).toBeInTheDocument();
    fireEvent.change(field, { target: { value: 'replacement' } });
    expect(within(dialog).queryByText(JOIN_SPACE_ID)).toBeNull();
    expect(within(dialog).queryByRole('button', { name: '确认加入' })).toBeNull();
    expect(writes(double, 'org.join.confirm')).toHaveLength(0);
  });

  function verifiedInput(dialog: HTMLElement, link = 'v4.example') {
    fireEvent.click(within(dialog).getByRole('tab', { name: '用邀请链接加入' }));
    const field = within(dialog).getByLabelText('邀请码或邀请链接');
    fireEvent.change(field, { target: { value: link } });
    return field;
  }

  it.each(['mobe://join#v4.example', 'mobe-invite:v4:example', 'v4.example', "'v4.example'"])(
    'discloses proof sharing and directly joins with %s', async (link) => {
      const double = port(() => joinResult(key));
      const dialog = await openDialog(double);
      const field = verifiedInput(dialog, link);
      expect(within(dialog).getByText(/向组织提供当前账号和设备证明/)).toBeVisible();
      expect(writes(double, 'org.join')).toHaveLength(0);
      fireEvent.click(within(dialog).getByRole('button', { name: '加入组织' }));
      const status = await within(dialog).findByText('已加入 partner');
      expect(status).toBeVisible();
      expect(field).not.toBeInTheDocument();
      const done = within(dialog).getByRole('button', { name: '完成' });
      expect(status.compareDocumentPosition(done) & Node.DOCUMENT_POSITION_FOLLOWING).not.toBe(0);
      expect(writes(double, 'org.join').map(({ params }) => params)).toEqual([{ link }]);
      for (const method of ['org.join.preview', 'org.join.confirm', 'org.request']) {
        expect(writes(double, method)).toHaveLength(0);
      }
    },
  );

  it.each([false, true])('continues only after the pending delay (cancel=%s)', async (cancel) => {
    const double = port(() => {
      if (writes(double, 'org.join').length === 1) {
        const { diagnostics } = domainError('REQUEST_PENDING', 'org.join', 'dispatched');
        throw new DomainError('REQUEST_PENDING', 'pending', { requestId: 'original', retryAfterMs: 5000 }, diagnostics);
      }
      return joinResult(key);
    });
    const dialog = await openDialog(double);
    const field = verifiedInput(dialog);
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); fireEvent.submit(field); });
      expect(within(dialog).getByText('等待组织核验这台设备')).toBeVisible();
      await act(async () => vi.advanceTimersByTimeAsync(4999));
      expect(writes(double, 'org.join')).toHaveLength(1);
      if (cancel) fireEvent.click(within(dialog).getByRole('button', { name: '停止等待' }));
      await act(async () => vi.advanceTimersByTimeAsync(1));
      expect(writes(double, 'org.join').map(({ params }) => params)).toEqual(
        Array.from({ length: cancel ? 1 : 2 }, () => ({ link: 'v4.example' })),
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows joined after sixty seconds of pending responses', async () => {
    const delays = [5000, 10000, 15000, 15000, 15000];
    const { diagnostics } = domainError('REQUEST_PENDING', 'org.join', 'dispatched');
    const double = port(() => {
      const retryAfterMs = delays.shift();
      if (retryAfterMs === undefined) return joinResult(key);
      throw new DomainError('REQUEST_PENDING', 'pending', { requestId: 'original', retryAfterMs }, diagnostics);
    });
    const dialog = await openDialog(double);
    const field = verifiedInput(dialog);
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); });
      await act(async () => vi.advanceTimersByTimeAsync(59999));
      expect(writes(double, 'org.join')).toHaveLength(5);
      expect(within(dialog).getByText('等待组织核验这台设备')).toBeVisible();
      await act(async () => vi.advanceTimersByTimeAsync(1));
      expect(writes(double, 'org.join')).toHaveLength(6);
      expect(within(dialog).getByText('已加入 partner')).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  });

  it('identifies the account and proof purpose without exposing the device name', async () => {
    const double = port(() => joinResult(key));
    await renderOrgShell(double, { extraModules: [{ id: 'device', pages: {}, sidebar: { deviceLabel: () => 'Test laptop' } }] });
    act(() => harnessShell().openPopover('org-dialog'));
    const dialog = await screen.findByRole('dialog', { name: '加入或创建组织' });
    verifiedInput(dialog);
    const submit = within(dialog).getByRole('button', { name: '加入组织' });
    expect(submit).toBeEnabled();
    expect(submit).toHaveAccessibleDescription('当前账号 test@example.invalid。加入会向组织提供当前账号和设备证明。');
    expect(dialog).not.toHaveTextContent('Test laptop');
    expect(writes(double, 'org.join')).toHaveLength(0);
    expect(writes(double, 'org.join.preview')).toHaveLength(0);
  });

  it('does not submit a verified invite while device eligibility is unknown', async () => {
    const double = port(() => joinResult(key));
    const dialog = await openDialog(double, { account: {
      ...authenticatedTestActions(),
      getAccountState: async () => ({ account: { status: 'authenticated', owner: 'account-ref' }, device: { status: 'unknown' } }),
    } });
    const input = verifiedInput(dialog);
    expect(within(dialog).getByRole('button', { name: '加入组织' })).toBeDisabled();
    fireEvent.submit(input);
    expect(within(dialog).getByText(/当前设备状态未确认/)).toBeVisible();
    expect(writes(double, 'org.join')).toHaveLength(0);
  });

  it('shows the account that a verified invitation will use before joining', async () => {
    const double = port(() => joinResult(key));
    const dialog = await openDialog(double, { account: {
      ...authenticatedTestActions(),
      getAccountState: async () => ({ account: { status: 'authenticated', owner: 'account-ref', username: 'second' }, device: { status: 'ready' } }),
    } });
    verifiedInput(dialog);
    expect(within(dialog).getByRole('button', { name: '加入组织' })).toHaveAccessibleDescription(/当前账号 second/);
    expect(writes(double, 'org.join')).toHaveLength(0);
  });

  it('does not join with a verified invitation when the current account cannot be identified', async () => {
    const double = port(() => joinResult(key));
    const dialog = await openDialog(double, { account: {
      ...authenticatedTestActions(),
      getAccountState: async () => ({ account: { status: 'authenticated' }, device: { status: 'ready' } }),
    } });
    fireEvent.submit(verifiedInput(dialog));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('无法核对当前账号');
    expect(writes(double, 'org.join')).toHaveLength(0);
  });

  it('stops at the deadline and lets the user paste the same invitation again', async () => {
    const { diagnostics } = domainError('REQUEST_PENDING', 'org.join', 'dispatched');
    const double = port(() => {
      if (writes(double, 'org.join').length > 8) return joinResult(key);
      throw new DomainError('REQUEST_PENDING', 'pending', { requestId: 'original', retryAfterMs: 15_000 }, diagnostics);
    });
    const dialog = await openDialog(double);
    const field = verifiedInput(dialog);
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); });
      await act(async () => vi.advanceTimersByTimeAsync(119_999));
      expect(within(dialog).getByText('等待组织核验这台设备')).toBeVisible();
      await act(async () => vi.advanceTimersByTimeAsync(1));
      expect(writes(double, 'org.join')).toHaveLength(8);
      expect(within(dialog).getByText(/组织列表.*同一条邀请链接/)).toBeVisible();
      expect(within(dialog).queryByRole('button', { name: '停止等待' })).toBeNull();
      fireEvent.change(field, { target: { value: 'v4.example' } });
      await act(async () => { fireEvent.submit(field); });
      expect(writes(double, 'org.join').map(({ params }) => params)).toEqual(Array(9).fill({ link: 'v4.example' }));
      expect(within(dialog).getByText('已加入 partner')).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([false, true])('does not infer success or resend after a lost response (new membership visible=%s)', async (visible) => {
    const rows: OrgRow[] = [{ org: 'group-acme', role: 'owner', current: true }];
    const double = orgPortDouble((method) => {
      if (method === 'org.list') return orgList(rows);
      if (method === 'targets') return { targets: [] };
      if (method === 'org.join') {
        if (visible) rows.push({ org: key, name: 'partner', role: 'member', spaceId: JOIN_SPACE_ID });
        throw domainError('TIMEOUT', 'org.join', 'unknown');
      }
      return notServed(method);
    });
    const dialog = await openDialog(double);
    const before = writes(double, 'org.list').length;
    const field = verifiedInput(dialog);
    fireEvent.submit(field);
    expect(await within(dialog).findByText(/结果未知.*组织列表/)).toBeVisible();
    expect(field).toHaveValue('');
    expect(within(dialog).queryByRole('button', { name: '完成' })).toBeNull();
    expect(writes(double, 'org.list').length).toBeGreaterThan(before);
    expect(writes(double, 'org.join')).toHaveLength(1);
    expect(writes(double, 'org.join.preview')).toHaveLength(0);
    expect(writes(double, 'org.join.confirm')).toHaveLength(0);
  });

  it.each([
    ['MEMBER_CONFLICT', /当前账号或设备与成员记录冲突.*请核对原账号，并联系组织所有者/],
    ['INVITE_INVALID', /链接可能无效，也可能是账号或设备与原记录冲突/],
    ['INVITE_EXPIRED', /邀请已过期/],
    ['INVITE_CONSUMED', /邀请已被使用/],
    ['IDENTITY_CONFLICT', /账号.*不匹配/],
    ['RATE_LIMITED', /核验邀请过于频繁/],
  ])('shows a specific neutral refusal for %s', async (code, message) => {
    const double = port(() => { throw domainError(code, 'org.join', 'dispatched'); });
    const dialog = await openDialog(double);
    fireEvent.submit(verifiedInput(dialog));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(message);
    expect(within(dialog).queryByText(/连接失败/)).toBeNull();
    expect(writes(double, 'org.join')).toHaveLength(1);
  });

  it.each(['INVITE_INVALID', 'SERVICE_UNAVAILABLE', 'TIMEOUT'])('never falls back on %s', async (code) => {
    const double = port(() => joinResult(key), () => { throw domainError(code, 'org.join.preview', 'dispatched'); });
    const dialog = await openDialog(double);
    joinIn(dialog, LINK);
    const alert = await within(dialog).findByRole('alert');
    if (code === 'INVITE_INVALID') expect(alert).toHaveTextContent(/链接可能无效，也可能是账号或设备与原记录冲突/);
    expect(within(dialog).queryByRole('button', { name: '确认加入' })).toBeNull();
    expect(writes(double, 'org.join')).toHaveLength(0);
    if (code === 'SERVICE_UNAVAILABLE') {
      expect(within(dialog).queryByRole('button', { name: '核对组织' })).toBeNull();
      expect(within(dialog).getByRole('button', { name: '取消' })).toBeEnabled();
    }
    expect(writes(double, 'org.request')).toHaveLength(0);
    expect(writes(double, 'org.join.confirm')).toHaveLength(0);
    expect([location.href, JSON.stringify(localStorage), JSON.stringify(sessionStorage)]
      .some((value) => value.includes(LINK))).toBe(false);
  });

  it.each([() => target('short'), () => ({ ...target(), expiresAtMs: Date.now() }),
    () => ({ ...target(), name: '' })])('rejects incomplete or expired previews', async (preview) => {
    const double = port(() => joinResult(key), preview);
    const dialog = await openDialog(double);
    joinIn(dialog, LINK);
    await within(dialog).findByRole('alert');
    expect(within(dialog).queryByRole('button', { name: '确认加入' })).toBeNull();
  });

  it.each(['account', 'device'])('stops a waiting verified invitation when the %s changes', async (change) => {
    const double = port(() => {
      const { diagnostics } = domainError('REQUEST_PENDING', 'org.join', 'dispatched');
      throw new DomainError('REQUEST_PENDING', 'pending', { requestId: 'original', retryAfterMs: 5000 }, diagnostics);
    });
    const source = createOrgLiveSource(orgBackendFor(double));
    const noop = () => undefined;
    const shell: OrgEntryShell = {
      currentOrgId: null, setCurrentOrgId: noop, popover: 'org-dialog', openPopover: noop, closePopover: noop, navigate: noop, toast: noop,
    };
    const dialog = (accountOwner: string, deviceReady = true) => (
      <OrgDomainProvider source={source}><OrgDialogScreen shell={shell} accountName="same" accountOwner={accountOwner} deviceReady={deviceReady} initialMode="join" /></OrgDomainProvider>
    );
    const view = render(dialog('first'));
    const field = screen.getByLabelText('邀请码或邀请链接');
    fireEvent.change(field, { target: { value: 'v4.example' } });
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); });
      expect(screen.getByRole('button', { name: '停止等待' })).toBeVisible();
      view.rerender(change === 'account' ? dialog('second') : dialog('first', false));
      await act(async () => vi.advanceTimersByTimeAsync(130_000));
      expect(writes(double, 'org.join')).toHaveLength(1);
      expect(screen.queryByRole('button', { name: '停止等待' })).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  function deviceDialog(double: ReturnType<typeof port>, ready = true) {
    const source = createOrgLiveSource(orgBackendFor(double));
    const noop = () => undefined;
    const shell: OrgEntryShell = {
      currentOrgId: null, setCurrentOrgId: vi.fn(), popover: 'org-dialog', openPopover: noop, closePopover: noop, navigate: noop, toast: noop,
    };
    const dialog = (deviceReady: boolean, accountOwner: string | null = 'first') => (
      <OrgDomainProvider source={source}>
        <OrgDialogScreen shell={shell} accountName="same" accountOwner={accountOwner} deviceReady={deviceReady} initialMode="join" />
      </OrgDomainProvider>
    );
    const view = render(dialog(ready));
    return {
      shell,
      setReady: (next: boolean) => view.rerender(dialog(next)),
      setOwner: (next: string | null) => view.rerender(dialog(ready, next)),
    };
  }

  it('rejects a checked invitation when the owner changes under the same displayed name', async () => {
    const double = port(() => joinResult(key));
    const { setOwner } = deviceDialog(double);
    joinIn(screen.getByRole('dialog'), LINK);
    await screen.findByRole('button', { name: '确认加入' });
    setOwner('second');
    setOwner('first');
    expect(screen.queryByRole('button', { name: '确认加入' })).toBeNull();
    expect(screen.getByLabelText('邀请码或邀请链接')).toHaveValue('');
    expect(writes(double, 'org.join.confirm')).toEqual([]);
  });

  it('never substitutes a display name for the signed-in owner', async () => {
    const double = port(() => joinResult(key));
    const { setOwner } = deviceDialog(double);
    setOwner(null);
    await act(async () => { fireEvent.submit(verifiedInput(screen.getByRole('dialog'))); });
    expect(writes(double, 'org.join')).toEqual([]);
    expect(screen.getByText(/无法核对当前账号/)).toBeVisible();
  });

  it.each([false, true])('checks the latest permission on a resumed invitation when the gateway changes, allowed=%s', async allowed => {
    const double = port(() => {
      if (writes(double, 'org.join').length > 1) return joinResult(key);
      const { diagnostics } = domainError('REQUEST_PENDING', 'org.join', 'dispatched');
      throw new DomainError('REQUEST_PENDING', 'pending', { requestId: 'original', retryAfterMs: 5000 }, diagnostics);
    });
    const noop = () => undefined;
    const shell: OrgEntryShell = {
      currentOrgId: null, setCurrentOrgId: noop, popover: 'org-dialog', openPopover: noop, closePopover: noop, navigate: noop, toast: noop,
    };
    const take = vi.fn(() => 'v4.example');
    const dialog = (ask: boolean) => (
      <OrgDomainProvider source={createOrgLiveSource(orgBackendFor(double), name => ({
        available: ask || allowed || name !== 'org.join',
      }))}>
        <OrgDialogScreen shell={shell} accountName="same" accountOwner="first" deviceReady initialMode="join"
          held={{ ask, markShown: noop, take }} />
      </OrgDomainProvider>
    );
    const view = render(dialog(true));
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '加入组织' })); });
      expect(screen.getByRole('button', { name: '停止等待' })).toBeVisible();
      view.rerender(dialog(false));
      await act(async () => vi.advanceTimersByTimeAsync(5000));
      expect(take).toHaveBeenCalledTimes(1);
      expect(writes(double, 'org.join')).toHaveLength(allowed ? 2 : 1);
      expect(Boolean(screen.queryByRole('button', { name: '完成' }))).toBe(allowed);
      expect(screen.queryByRole('button', { name: '停止等待' })).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('cannot start an invitation preview on an unconfirmed device', async () => {
    const double = port(() => joinResult(key));
    deviceDialog(double, false);
    const input = screen.getByLabelText('邀请码或邀请链接');
    fireEvent.change(input, { target: { value: LINK } });
    await act(async () => { fireEvent.submit(input); });
    expect(double.calls.filter(call => call.method.startsWith('org.join'))).toEqual([]);
    expect(screen.getByText(/当前设备状态未确认/)).toBeVisible();
    expect(screen.getByRole('button', { name: '核对组织' })).toBeDisabled();
  });

  it.each(['org.join.preview', 'org.join.confirm', 'org.join'])('rechecks access before calling %s', async method => {
    let allowed = true;
    const double = port(() => joinResult(key));
    const orgSource = createOrgLiveSource(orgBackendFor(double), name => ({ available: allowed || name !== method }));
    const dialog = await openDialog(double, { orgSource });
    const input = verifiedInput(dialog, method === 'org.join' ? 'v4.example' : LINK);
    if (method === 'org.join.confirm') {
      fireEvent.submit(input);
      await within(dialog).findByRole('button', { name: '确认加入' });
    }
    allowed = false;
    if (method === 'org.join.confirm') fireEvent.click(within(dialog).getByRole('button', { name: '确认加入' }));
    else fireEvent.submit(input);
    await act(async () => {});
    expect(writes(double, method)).toHaveLength(0);
    expect(within(dialog).queryByRole('button', { name: '确认加入' })).toBeNull();
  });

  it('stops querying a pending invitation when access is withdrawn', async () => {
    let allowed = true;
    const double = port(() => {
      const { diagnostics } = domainError('REQUEST_PENDING', 'org.join', 'dispatched');
      throw new DomainError('REQUEST_PENDING', 'pending', { requestId: 'original', retryAfterMs: 5000 }, diagnostics);
    });
    const orgSource = createOrgLiveSource(orgBackendFor(double), name => ({ available: allowed || name !== 'org.join' }));
    const input = verifiedInput(await openDialog(double, { orgSource }));
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(input); });
      allowed = false;
      await act(async () => vi.advanceTimersByTimeAsync(5000));
      expect(writes(double, 'org.join')).toHaveLength(1);
      expect(screen.queryByRole('button', { name: '停止等待' })).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it.each(['visible', 'pending'])('retires a %s preview when device readiness is lost', async stage => {
    let reply!: (value: unknown) => void;
    const double = port(() => joinResult(key), () => new Promise(resolve => { reply = resolve; }));
    const { setReady } = deviceDialog(double);
    joinIn(screen.getByRole('dialog'), LINK);
    await waitFor(() => expect(writes(double, 'org.join.preview')).toHaveLength(1));
    if (stage === 'visible') {
      await act(async () => reply(target()));
      await screen.findByRole('button', { name: '确认加入' });
    }
    setReady(false);
    if (stage === 'pending') {
      setReady(true);
      await act(async () => reply(target()));
    }
    await act(async () => { screen.queryByRole('button', { name: '确认加入' })?.click(); });
    expect(writes(double, 'org.join.confirm')).toHaveLength(0);
    expect(writes(double, 'org.join')).toHaveLength(0);
    expect(screen.queryByRole('button', { name: '确认加入' })).toBeNull();
  });

  it.each(['org.join.confirm', 'org.join'])('does not apply a late %s reply after device readiness is lost', async method => {
    let reply!: (value: unknown) => void;
    const double = port(() => new Promise(resolve => { reply = resolve; }));
    const { setReady, shell } = deviceDialog(double);
    const dialog = screen.getByRole('dialog');
    if (method === 'org.join.confirm') {
      joinIn(dialog, LINK);
      fireEvent.click(await screen.findByRole('button', { name: '确认加入' }));
    } else {
      fireEvent.submit(verifiedInput(dialog));
    }
    await waitFor(() => expect(writes(double, method)).toHaveLength(1));
    setReady(false);
    setReady(true);
    await act(async () => reply(joinResult(key)));
    expect(shell.setCurrentOrgId).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
    expect(screen.getByText(/加入结果未知/)).toBeVisible();
    expect(writes(double, method)).toHaveLength(1);
  });

  it('discards checked and pending targets across session changes and restores the opener on exit', async () => {
    const first = port(() => joinResult(key));
    let finish: (value: unknown) => void = () => undefined;
    const second = port(() => joinResult(key), () => new Promise((resolve) => { finish = resolve; }));
    const source = (double: ReturnType<typeof port>) => createOrgLiveSource(orgBackendFor(double));
    const opener = document.createElement('button');
    document.body.appendChild(opener);
    opener.focus();
    const noop = () => undefined;
    const shell: OrgEntryShell = {
      currentOrgId: null, setCurrentOrgId: noop, popover: 'org-dialog', openPopover: noop,
      closePopover: () => view.unmount(), navigate: noop, toast: noop,
    };
    const dialog = (value: OrgDomainSource, accountName = 'first') => (
      <OrgDomainProvider source={value}><OrgDialogScreen shell={shell} accountName={accountName} accountOwner={accountName} deviceReady initialMode="join" /></OrgDomainProvider>
    );
    const stable = source(first);
    const view = render(dialog(stable));
    const field = () => screen.getByLabelText('邀请码或邀请链接');
    const submit = () => {
      fireEvent.change(field(), { target: { value: 'test-input' } });
      fireEvent.submit(field());
    };
    submit();
    await screen.findByText(JOIN_SPACE_ID);
    view.rerender(dialog(stable, 'second'));
    expect(screen.queryByText(JOIN_SPACE_ID)).toBeNull();
    expect(field()).toHaveValue('');
    submit();
    expect(await screen.findByRole('heading', { name: /核对组织 partner/ })).toHaveTextContent('当前账号 second');
    const pending = source(second);
    view.rerender(dialog(pending));
    expect(screen.queryByText(JOIN_SPACE_ID)).toBeNull();
    expect(field()).toHaveValue('');
    submit();
    view.rerender(dialog(pending, 'second'));
    await act(async () => finish(target()));
    expect(screen.queryByRole('button', { name: '确认加入' })).toBeNull();
    expect(field()).toHaveValue('');
    submit();
    view.rerender(dialog(source(first)));
    await act(async () => finish(target()));
    expect(screen.queryByRole('button', { name: '确认加入' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    await waitFor(() => expect(opener).toHaveFocus());
    opener.remove();
    expect(writes(first, 'org.join.confirm')).toHaveLength(0);
    expect(writes(second, 'org.join.confirm')).toHaveLength(0);
  });

  it('drops a revoked preview before another attempt', async () => {
    const double = port(() => { throw domainError('INVITE_INVALID', 'org.join.confirm', 'dispatched'); });
    const dialog = await openDialog(double);
    joinIn(dialog, LINK);
    fireEvent.click(await within(dialog).findByRole('button', { name: '确认加入' }));
    await within(dialog).findByRole('alert');
    expect(within(dialog).queryByText(JOIN_SPACE_ID)).toBeNull();
    expect(writes(double, 'org.join.confirm')).toHaveLength(1);
  });

  it('asks for a new invitation when confirmation reports withdrawal', async () => {
    const double = port(() => { throw domainError('INVITE_WITHDRAWN', 'org.join.confirm', 'dispatched'); });
    const dialog = await openDialog(double);
    joinIn(dialog, LINK);
    fireEvent.click(await within(dialog).findByRole('button', { name: '确认加入' }));
    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveTextContent('这条邀请的设备批准已撤回');
    expect(alert).toHaveTextContent('请让组织所有者重新生成邀请链接');
    expect(within(dialog).queryByText(JOIN_SPACE_ID)).toBeNull();
    expect(writes(double, 'org.join.confirm')).toHaveLength(1);
    expect(writes(double, 'org.join')).toHaveLength(0);
  });

  const pendingWith = (data: Record<string, unknown>) => {
    const { diagnostics } = domainError('REQUEST_PENDING', 'org.join', 'dispatched');
    return new DomainError('REQUEST_PENDING', 'pending', data, diagnostics);
  };
  const EARLIER_WAIT = '这台设备之前的加入申请仍在处理，约一分钟后会自动用新链接继续。';
  const joinSends = (double: ReturnType<typeof port>) => writes(double, 'org.join').map(({ params }) => params);

  it('waits for an earlier request and then joins although the request id changed', async () => {
    const double = port(() => {
      const sends = writes(double, 'org.join').length;
      if (sends === 1) throw pendingWith({ requestId: 'earlier', retryAfterMs: 65_000, earlierRequest: true });
      if (sends === 2) throw pendingWith({ requestId: 'replaced', retryAfterMs: 5000 });
      return joinResult(key);
    });
    const dialog = await openDialog(double);
    const field = verifiedInput(dialog);
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); });
      expect(within(dialog).getByText(EARLIER_WAIT)).toBeVisible();
      expect(within(dialog).queryByText('等待组织核验这台设备')).toBeNull();
      await act(async () => vi.advanceTimersByTimeAsync(64_999));
      expect(joinSends(double)).toEqual([{ link: 'v4.example' }]);
      await act(async () => vi.advanceTimersByTimeAsync(1));
      expect(joinSends(double)).toEqual([{ link: 'v4.example' }, { link: 'v4.example' }]);
      expect(within(dialog).getByText('等待组织核验这台设备')).toBeVisible();
      expect(within(dialog).queryByText(EARLIER_WAIT)).toBeNull();
      await act(async () => vi.advanceTimersByTimeAsync(5000));
      expect(joinSends(double)).toEqual([{ link: 'v4.example' }, { link: 'v4.example' }, { link: 'v4.example' }]);
      expect(within(dialog).getByText('已加入 partner')).toBeVisible();
      expect([location.href, JSON.stringify(localStorage), JSON.stringify(sessionStorage)]
        .some((value) => value.includes('v4.example'))).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it('ends the old invitation wait when a newer link takes over', async () => {
    const double = port(() => {
      if (writes(double, 'org.join').length === 1) {
        throw pendingWith({ requestId: 'original', retryAfterMs: 5000 });
      }
      throw domainError('INVITE_SUPERSEDED', 'org.join', 'dispatched');
    });
    const dialog = await openDialog(double);
    const field = verifiedInput(dialog);
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); });
      await act(async () => vi.advanceTimersByTimeAsync(5000));
      expect(within(dialog).getByRole('alert')).toHaveTextContent('已改用新的邀请链接');
      expect(within(dialog).queryByRole('button', { name: '停止等待' })).toBeNull();
      expect(field).toHaveValue('');
      await act(async () => { fireEvent.submit(field); });
      await act(async () => vi.advanceTimersByTimeAsync(130_000));
      expect(joinSends(double)).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('sends the promised retry when the earlier request is reported after the normal deadline', async () => {
    const double = port(() => {
      if (writes(double, 'org.join').length > 1) return joinResult(key);
      return new Promise((_, reject) => {
        setTimeout(() => reject(pendingWith({ requestId: 'earlier', retryAfterMs: 65_000, earlierRequest: true })), 130_000);
      });
    });
    const dialog = await openDialog(double);
    const field = verifiedInput(dialog);
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); });
      await act(async () => vi.advanceTimersByTimeAsync(130_000));
      expect(within(dialog).getByText(EARLIER_WAIT)).toBeVisible();
      await act(async () => vi.advanceTimersByTimeAsync(64_999));
      expect(joinSends(double)).toHaveLength(1);
      await act(async () => vi.advanceTimersByTimeAsync(1));
      expect(joinSends(double)).toEqual([{ link: 'v4.example' }, { link: 'v4.example' }]);
      expect(within(dialog).getByText('已加入 partner')).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  });

  it('limits an unreasonable wait for an earlier request', async () => {
    const double = port(() => {
      if (writes(double, 'org.join').length > 1) return joinResult(key);
      throw pendingWith({ requestId: 'earlier', retryAfterMs: 86_400_000, earlierRequest: true });
    });
    const dialog = await openDialog(double);
    const field = verifiedInput(dialog);
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); });
      await act(async () => vi.advanceTimersByTimeAsync(119_999));
      expect(joinSends(double)).toHaveLength(1);
      await act(async () => vi.advanceTimersByTimeAsync(1));
      expect(joinSends(double)).toHaveLength(2);
      expect(within(dialog).getByText('已加入 partner')).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  });

  it('extends the deadline of an earlier request only once', async () => {
    const double = port(() => { throw pendingWith({ requestId: 'earlier', retryAfterMs: 65_000, earlierRequest: true }); });
    const dialog = await openDialog(double);
    const field = verifiedInput(dialog);
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); });
      await act(async () => vi.advanceTimersByTimeAsync(65_000));
      expect(joinSends(double)).toHaveLength(2);
      expect(within(dialog).getByText(/组织列表.*同一条邀请链接/)).toBeVisible();
      await act(async () => vi.advanceTimersByTimeAsync(130_000));
      expect(joinSends(double)).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('stops when the request id changes a second time', async () => {
    const double = port(() => {
      const ids = [{ requestId: 'earlier', retryAfterMs: 65_000, earlierRequest: true },
        { requestId: 'replaced', retryAfterMs: 5000 }];
      throw pendingWith(ids[writes(double, 'org.join').length - 1] ?? { requestId: 'third', retryAfterMs: 5000 });
    });
    const dialog = await openDialog(double);
    const field = verifiedInput(dialog);
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); });
      await act(async () => vi.advanceTimersByTimeAsync(65_000));
      await act(async () => vi.advanceTimersByTimeAsync(5000));
      expect(joinSends(double)).toHaveLength(3);
      expect(within(dialog).getByText(/组织列表.*同一条邀请链接/)).toBeVisible();
      await act(async () => vi.advanceTimersByTimeAsync(130_000));
      expect(joinSends(double)).toHaveLength(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it('posts nothing more after stopping the wait for an earlier request', async () => {
    const double = port(() => { throw pendingWith({ requestId: 'earlier', retryAfterMs: 65_000, earlierRequest: true }); });
    const dialog = await openDialog(double);
    const field = verifiedInput(dialog);
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); });
      expect(within(dialog).getByRole('button', { name: '停止等待' })).toBeVisible();
      fireEvent.click(within(dialog).getByRole('button', { name: '停止等待' }));
      await act(async () => vi.advanceTimersByTimeAsync(130_000));
      expect(joinSends(double)).toEqual([{ link: 'v4.example' }]);
      expect(within(dialog).queryByRole('button', { name: '停止等待' })).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('still stops at a changed request id when the daemon does not report an earlier request', async () => {
    const double = port(() => { throw pendingWith({ requestId: `request-${writes(double, 'org.join').length}`, retryAfterMs: 5000 }); });
    const dialog = await openDialog(double);
    const field = verifiedInput(dialog);
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); });
      await act(async () => vi.advanceTimersByTimeAsync(130_000));
      expect(joinSends(double)).toHaveLength(2);
      expect(within(dialog).getByText(/组织列表.*同一条邀请链接/)).toBeVisible();
      expect(within(dialog).queryByText(EARLIER_WAIT)).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it.each(['INVITE_EXPIRED', 'INVITE_CONSUMED', 'INVITE_WITHDRAWN', 'INVITE_INVALID'])(
    'says that a new link can be pasted again after %s', async (code) => {
      const double = port(() => { throw domainError(code, 'org.join', 'dispatched'); });
      const dialog = await openDialog(double);
      fireEvent.submit(verifiedInput(dialog));
      expect(await within(dialog).findByRole('alert')).toHaveTextContent('如果刚换了新链接，请再粘贴一次。');
      expect(joinSends(double)).toHaveLength(1);
    });

  it('shows waiting-for-owner text after 5 s during an in-flight join, not earlier', async () => {
    let resolveJoin: ((value: unknown) => void) | undefined;
    const double = port(() => new Promise((resolve) => { resolveJoin = resolve; }));
    const dialog = await openDialog(double);
    const field = verifiedInput(dialog);
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); });
      await act(async () => vi.advanceTimersByTimeAsync(4999));
      expect(within(dialog).queryByText('正在加入，可能要等组织所有者的设备确认…')).toBeNull();
      await act(async () => vi.advanceTimersByTimeAsync(1));
      expect(within(dialog).getByText('正在加入，可能要等组织所有者的设备确认…')).toBeVisible();
      await act(async () => { resolveJoin?.(joinResult('group-x')); });
      expect(within(dialog).queryByText('正在加入，可能要等组织所有者的设备确认…')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not show waiting-for-owner text when join resolves before 5 s', async () => {
    let resolveJoin: ((value: unknown) => void) | undefined;
    const double = port(() => new Promise((resolve) => { resolveJoin = resolve; }));
    const dialog = await openDialog(double);
    const field = verifiedInput(dialog);
    vi.useFakeTimers();
    try {
      await act(async () => { fireEvent.submit(field); });
      await act(async () => vi.advanceTimersByTimeAsync(2000));
      await act(async () => { resolveJoin?.(joinResult('group-x')); });
      await act(async () => vi.advanceTimersByTimeAsync(5000));
      expect(within(dialog).queryByText('正在加入，可能要等组织所有者的设备确认…')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('explains retry-first new-home recovery for not-a-member/not-invited', async () => {
    const notInvitedDouble = port(() => {
      const { diagnostics } = domainError('not-a-member', 'org.join', 'dispatched');
      throw new DomainError('not-a-member', 'not-a-member', { spaceId: 'sp-1', reason: 'not-invited' }, diagnostics);
    });
    const dialog = await openDialog(notInvitedDouble);
    fireEvent.submit(verifiedInput(dialog));
    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveTextContent('等待组织所有者确认超时。');
    expect(alert).toHaveTextContent('先在这里用同一条邀请再试一次');
    expect(alert).toHaveTextContent('如果提示邀请已经用过');
    expect(alert).toHaveTextContent('请向所有者要一条新邀请，并改用新的数据目录');
    expect(alert).toHaveTextContent('MOBE_HOME=');
  });

  it.each([
    { reason: 'holder-not-ready', shown: ['对方设备还没准备好', '请稍等一会儿再试'], absent: '组织服务暂时不可用。' },
    { reason: 'orgfs-closing', shown: ['组织服务暂时不可用。'], absent: '对方设备还没准备好' },
  ])('explains unavailable/$reason after a join', async ({ reason, shown, absent }) => {
    const double = port(() => {
      const { diagnostics } = domainError('unavailable', 'org.join', 'dispatched');
      throw new DomainError('unavailable', 'unavailable', { spaceId: 'sp-1', reason }, diagnostics);
    });
    const dialog = await openDialog(double);
    fireEvent.submit(verifiedInput(dialog));
    const alert = await within(dialog).findByRole('alert');
    for (const text of shown) expect(alert).toHaveTextContent(text);
    expect(alert).not.toHaveTextContent(absent);
  });

  it('preserves existing not-a-member copy for other reasons', async () => {
    const otherDouble = port(() => {
      const { diagnostics } = domainError('not-a-member', 'org.join', 'dispatched');
      throw new DomainError('not-a-member', 'not-a-member', { spaceId: 'sp-1', reason: 'supplier-not-online' }, diagnostics);
    });
    const dialog = await openDialog(otherDouble);
    fireEvent.submit(verifiedInput(dialog));
    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveTextContent('尚未成为组织成员');
    expect(alert).toHaveTextContent('等邀请人完成成员同步后重试');
    expect(alert).not.toHaveTextContent('新的数据目录');
  });

  it('refreshes on a missing receipt without confirming again', async () => {
    const double = port(() => { throw domainError('TIMEOUT', 'org.join.confirm', 'unknown'); });
    const dialog = await openDialog(double);
    joinIn(dialog, LINK);
    const confirm = await within(dialog).findByRole('button', { name: '确认加入' });
    const before = writes(double, 'org.list').length;
    fireEvent.click(confirm);
    await within(dialog).findByText(/结果未知/);
    expect(writes(double, 'org.list').length).toBeGreaterThan(before);
    expect(writes(double, 'org.join.confirm')).toHaveLength(1);
    expect(writes(double, 'org.join')).toHaveLength(0);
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
