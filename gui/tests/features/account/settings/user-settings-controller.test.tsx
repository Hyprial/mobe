/*
 * Decision record (GUI rework P4 layer D, 2026-12-09): the 用户设置 controller and view rendered together under
 * the shared notification harness, over fake ports. Pinned: 显示名称 is sent once and its conflict, unknown,
 * refused and failed outcomes; the appearance choice; the sign-in block for each account read outcome; the
 * account page's refresh and logout entry, which exists only with both the logout port and the confirmation.
 */
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { DomainError, TransportError, type DispatchState, type RequestDiagnostics } from '../../../../src/client';
import {
  PROFILE_COPY,
  ProfileConflict,
  UserSettingsView,
  useUserSettingsController,
  type AccountActions,
  type ThemeChoice,
  type UserProfile,
  type UserProfileApis,
  type UserSettingsSection,
} from '../../../../src/features/account';
import { expectUnavailableToast, renderWithNotifications } from '../../../support/notify-harness';

interface PageProps {
  readonly accountActions: AccountActions;
  readonly profile?: UserProfileApis;
  readonly section?: UserSettingsSection;
  readonly connected?: boolean;
  readonly onAskLogout?: () => void;
}

function Page({ accountActions, profile, section, connected = true, onAskLogout }: PageProps) {
  const [theme, setTheme] = useState<ThemeChoice>('system');
  const { model, actions } = useUserSettingsController({
    section,
    accountActions,
    connected,
    profile,
    theme,
    onChooseTheme: setTheme,
    deviceName: null,
    onOpenSection: () => undefined,
    ...(onAskLogout ? { onAskLogout } : {}),
  });
  return <UserSettingsView model={model} actions={actions} />;
}

const diag = (dispatch: DispatchState): RequestDiagnostics => ({
  method: 'user.profile.set', requestId: null, status: null, dispatch,
  catalogDigest: null, attempts: 1, startedAt: 0, durationMs: 0,
});

function signedIn(extra: AccountActions = {}): AccountActions {
  return {
    getAccountState: vi.fn(async () => ({
      account: { status: 'authenticated' as const, owner: 'owner@example.invalid' },
      device: { status: 'ready' as const },
    })),
    ...extra,
  };
}

function profilePort(first: UserProfile = { displayName: 'Old', revision: 3 }) {
  const get = vi.fn<(signal?: AbortSignal) => Promise<UserProfile>>().mockResolvedValueOnce(first);
  const set = vi.fn<(name: string, revision: number) => Promise<UserProfile>>();
  return { get, set, apis: { get, set } satisfies UserProfileApis };
}

async function editName(name: string) {
  const user = userEvent.setup();
  const field = await screen.findByLabelText('显示名称');
  await user.clear(field);
  if (name) await user.type(field, name);
  await user.click(screen.getByRole('button', { name: '保存' }));
  return field as HTMLInputElement;
}

describe('用户设置 · 显示名称', () => {
  it('keeps an editable name when profile ports are declined without assuming any saved value', async () => {
    const refusal = { code: 'METHOD_NOT_FOUND', source: 'user.profile.get' };
    renderWithNotifications(<Page accountActions={signedIn()} profile={{ refusals: { get: refusal, set: refusal } }} section="display-name" />);
    const field = await editName('New');
    expectUnavailableToast('保存显示名称暂不可用。');
    expect(field.value).toBe('New');
    expect(screen.queryByText(PROFILE_COPY.saved('New'))).toBeNull();
  });

  it('sends the target once with the read revision and reports the saved name', async () => {
    const port = profilePort();
    port.set.mockResolvedValueOnce({ displayName: 'New', revision: 4 });
    renderWithNotifications(<Page accountActions={signedIn()} profile={port.apis} section="display-name" />);
    const field = await editName('New');
    expect(await screen.findByText(PROFILE_COPY.saved('New'))).toBeInTheDocument();
    expect(port.set).toHaveBeenCalledTimes(1);
    expect(port.set).toHaveBeenCalledWith('New', 3);
    expect(field.value).toBe('New');
  });

  it('refuses an empty name locally and sends nothing', async () => {
    const port = profilePort();
    renderWithNotifications(<Page accountActions={signedIn()} profile={port.apis} section="display-name" />);
    await editName('');
    expect(await screen.findByText('显示名称不能为空。')).toBeInTheDocument();
    expect(port.set).not.toHaveBeenCalled();
  });

  it('takes the daemon value on a conflict, says so, and saves the next edit against the new revision', async () => {
    const port = profilePort();
    port.set.mockRejectedValueOnce(new ProfileConflict({ displayName: 'Elsewhere', revision: 5 }));
    renderWithNotifications(<Page accountActions={signedIn()} profile={port.apis} section="display-name" />);
    const field = await editName('New');
    expect(await screen.findByText(PROFILE_COPY.conflict)).toBeInTheDocument();
    expect(field.value).toBe('Elsewhere');
    port.set.mockResolvedValueOnce({ displayName: 'Mine', revision: 6 });
    await editName('Mine');
    await waitFor(() => expect(port.set).toHaveBeenLastCalledWith('Mine', 5));
    expect(port.set).toHaveBeenCalledTimes(2);
  });

  it('on an unknown outcome reads again and reports the target when the daemon has it, without resending', async () => {
    const port = profilePort();
    port.set.mockRejectedValueOnce(new TransportError('timeout', 'REQUEST_TIMEOUT', 'timeout', diag('unknown')));
    port.get.mockResolvedValueOnce({ displayName: 'New', revision: 4 });
    renderWithNotifications(<Page accountActions={signedIn()} profile={port.apis} section="display-name" />);
    await editName('New');
    expect(await screen.findByText(PROFILE_COPY.saved('New'))).toBeInTheDocument();
    expect(port.set).toHaveBeenCalledTimes(1);
    expect(port.get).toHaveBeenCalledTimes(2);
  });

  it('on an unknown outcome shows the unchanged daemon value and says nothing was resent', async () => {
    const port = profilePort();
    port.set.mockRejectedValueOnce(new DomainError('SUBMIT_OUTCOME_UNKNOWN', 'unknown', null, diag('dispatched')));
    port.get.mockResolvedValueOnce({ displayName: 'Old', revision: 3 });
    renderWithNotifications(<Page accountActions={signedIn()} profile={port.apis} section="display-name" />);
    const field = await editName('New');
    expect(await screen.findByText(PROFILE_COPY.unknownSettled)).toBeInTheDocument();
    expect(field.value).toBe('Old');
    expect(port.set).toHaveBeenCalledTimes(1);
  });

  it('on an unknown outcome whose re-read fails asks for a later check and does not resend', async () => {
    const port = profilePort();
    port.set.mockRejectedValueOnce(new TransportError('timeout', 'REQUEST_TIMEOUT', 'timeout', diag('unknown')));
    port.get.mockRejectedValueOnce(new Error('offline'));
    renderWithNotifications(<Page accountActions={signedIn()} profile={port.apis} section="display-name" />);
    await editName('New');
    expect(await screen.findByText(PROFILE_COPY.unknownUnread)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '保存' })).toBeNull();
    expect(screen.getByLabelText('显示名称')).toHaveValue('New');
    port.get.mockResolvedValueOnce({ displayName: 'New', revision: 4 });
    await userEvent.click(screen.getByRole('button', { name: '重新核对' }));
    expect(await screen.findByText(PROFILE_COPY.saved('New'))).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '保存' })).toBeEnabled();
    expect(port.get).toHaveBeenCalledTimes(3);
    expect(port.set).toHaveBeenCalledTimes(1);
  });

  it('reports a refusal before dispatch as unavailable and keeps the control', async () => {
    const port = profilePort();
    port.set.mockRejectedValueOnce(new DomainError('METHOD_NOT_FOUND', 'refused', null, diag('not-dispatched')));
    renderWithNotifications(<Page accountActions={signedIn()} profile={port.apis} section="display-name" />);
    await editName('New');
    await waitFor(() => expectUnavailableToast(`${PROFILE_COPY.subject}暂不可用。`));
    expect(screen.getByRole('button', { name: '保存' })).toBeEnabled();
    expect(screen.getByLabelText('显示名称')).toBeEnabled();
  });

  it('keeps the draft after a storage refusal and retries only on explicit save', async () => {
    const port = profilePort();
    port.set.mockRejectedValueOnce(new DomainError('DAEMON_UNAVAILABLE', 'busy', null, diag('dispatched')));
    port.set.mockResolvedValueOnce({ displayName: 'New', revision: 4 });
    renderWithNotifications(<Page accountActions={signedIn()} profile={port.apis} section="display-name" />);
    const field = await editName('New');
    expect(await screen.findByText(/暂时无法保存显示名称/)).toBeInTheDocument();
    expect(field.value).toBe('New');
    expect(port.set).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole('button', { name: '保存' }));
    expect(await screen.findByText(PROFILE_COPY.saved('New'))).toBeInTheDocument();
    expect(port.set.mock.calls).toEqual([['New', 3], ['New', 3]]);
  });

  it('shows a dispatched failure with its code', async () => {
    const port = profilePort();
    port.set.mockRejectedValueOnce(new DomainError('PROFILE_NAME_INVALID', 'invalid', null, diag('dispatched')));
    renderWithNotifications(<Page accountActions={signedIn()} profile={port.apis} section="display-name" />);
    await editName('New');
    expect(await screen.findByText(PROFILE_COPY.failed('PROFILE_NAME_INVALID'))).toBeInTheDocument();
  });

  it('drops a save that answers after the connection changed', async () => {
    const first = profilePort();
    let answer!: (value: UserProfile) => void;
    first.set.mockReturnValueOnce(new Promise<UserProfile>((resolve) => { answer = resolve; }));
    const second = profilePort({ displayName: 'Other', revision: 9 });
    function Switchable() {
      const [apis, setApis] = useState<UserProfileApis>(first.apis);
      return (
        <>
          <button type="button" onClick={() => setApis(second.apis)}>换连接</button>
          <Page accountActions={signedIn()} profile={apis} section="display-name" />
        </>
      );
    }
    renderWithNotifications(<Switchable />);
    await editName('New');
    await userEvent.setup().click(screen.getByRole('button', { name: '换连接' }));
    await waitFor(() => expect((screen.getByLabelText('显示名称') as HTMLInputElement).value).toBe('Other'));
    await act(async () => { answer({ displayName: 'New', revision: 4 }); });
    expect((screen.getByLabelText('显示名称') as HTMLInputElement).value).toBe('Other');
    expect(screen.queryByText(PROFILE_COPY.saved('New'))).toBeNull();
    expect(screen.getByRole('button', { name: '保存' })).toBeEnabled();
  });

  it('shows no old name once the ports lose the profile read', async () => {
    const first = profilePort();
    function Switchable() {
      const [apis, setApis] = useState<UserProfileApis>(first.apis);
      return (
        <>
          <button type="button" onClick={() => setApis({ set: first.set })}>换连接</button>
          <Page accountActions={signedIn()} profile={apis} section="profile" />
        </>
      );
    }
    renderWithNotifications(<Switchable />);
    expect(await screen.findByText('Old')).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: '换连接' }));
    await waitFor(() => expect(screen.queryByText('Old')).toBeNull());
    expect(screen.queryByText('显示名称')).toBeNull();
    expect(first.get).toHaveBeenCalledTimes(1);
  });

  it('offers a retry when the profile read fails', async () => {
    const get = vi.fn<(signal?: AbortSignal) => Promise<UserProfile>>()
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({ displayName: 'Old', revision: 3 });
    renderWithNotifications(<Page accountActions={signedIn()} profile={{ get, set: vi.fn() }} section="display-name" />);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('显示名称读取失败');
    await userEvent.setup().click(within(alert).getByRole('button', { name: '重试' }));
    expect(((await screen.findByLabelText('显示名称')) as HTMLInputElement).value).toBe('Old');
  });
});

describe('用户设置 · 外观', () => {
  it('marks the chosen theme', async () => {
    renderWithNotifications(<Page accountActions={signedIn()} section="appearance" />);
    await userEvent.setup().click(screen.getByRole('radio', { name: '深色' }));
    expect(screen.getByRole('radio', { name: '深色' })).toBeChecked();
    expect(screen.getByRole('radio', { name: '跟随系统' })).not.toBeChecked();
  });
});

describe('用户设置 · 账号登录', () => {
  const signedOutState = async () => ({
    account: { status: 'unauthenticated' as const },
    device: { status: 'not-ready' as const },
  });

  it('heads the list with 未登录 and 登录 mobe for a signed-out account with a login action', async () => {
    renderWithNotifications(<Page accountActions={{ getAccountState: signedOutState, authenticateAccount: vi.fn() }} />);
    const block = await screen.findByRole('region', { name: '账号登录' });
    expect(await within(block).findByRole('status')).toHaveTextContent('未登录');
    expect(within(block).getByRole('button', { name: '登录 mobe' })).toBeEnabled();
    expect(screen.queryByRole('button', { name: /^账号与登录/ })).toBeNull();
  });

  it('offers no 登录 mobe without a login action, only the refresh', async () => {
    renderWithNotifications(<Page accountActions={{ getAccountState: signedOutState }} />);
    const block = await screen.findByRole('region', { name: '账号登录' });
    expect(await within(block).findByRole('status')).toHaveTextContent('未登录');
    expect(within(block).queryByRole('button', { name: '登录 mobe' })).toBeNull();
    expect(within(block).getByRole('button', { name: '刷新账号状态' })).toBeInTheDocument();
  });

  it('shows no status line and notifies nothing when the status read is refused before dispatch', async () => {
    const getAccountState = vi.fn(async () => ({
      account: { status: 'unavailable' as const, refusal: { code: 'METHOD_NOT_FOUND', source: 'onboarding.status' } },
      device: { status: 'not-ready' as const },
    }));
    renderWithNotifications(<Page accountActions={{ getAccountState }} />);
    const block = await screen.findByRole('region', { name: '账号登录' });
    await waitFor(() => expect(within(block).getByRole('button', { name: '刷新账号状态' })).toBeEnabled());
    expect(within(block).queryByRole('status')).toBeNull();
    expect(within(block).queryByRole('alert')).toBeNull();
    expect(document.querySelector('.toast')).toBeNull();
  });

  it('shows a dispatched read failure as an error', async () => {
    renderWithNotifications(<Page accountActions={{ getAccountState: vi.fn().mockRejectedValue(new Error('down')) }} />);
    const block = await screen.findByRole('region', { name: '账号登录' });
    expect(await within(block).findByRole('alert')).toHaveTextContent('账号服务不可用，请检查本机服务后刷新状态。');
  });

  it('shows an unknown receipt with its own message, never as signed in', async () => {
    const getAccountState = async () => ({
      account: { status: 'unknown' as const, message: '未收到登录结果，请刷新账号状态。' },
      device: { status: 'not-ready' as const },
    });
    renderWithNotifications(<Page accountActions={{ getAccountState, authenticateAccount: vi.fn() }} />);
    const block = await screen.findByRole('region', { name: '账号登录' });
    expect(await within(block).findByRole('status')).toHaveTextContent('未收到登录结果，请刷新账号状态。');
    expect(screen.queryByText(/（本机账号）/)).toBeNull();
  });

  it('has no sign-in block, and still offers 外观, when there is neither a read nor a login action', () => {
    renderWithNotifications(<Page accountActions={{}} connected={false} />);
    expect(screen.queryByRole('region', { name: '账号登录' })).toBeNull();
    expect(screen.getByRole('button', { name: /^外观/ })).toBeInTheDocument();
  });

  it('has no sign-in block for a signed-in account', async () => {
    renderWithNotifications(<Page accountActions={signedIn()} />);
    expect(await screen.findByRole('button', { name: /^账号与登录/ })).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '账号登录' })).toBeNull();
  });
});

describe('用户设置 · 账号与登录', () => {
  it('reads the account again on 刷新账号状态', async () => {
    const actions = signedIn();
    renderWithNotifications(<Page accountActions={actions} section="account" />);
    expect(await screen.findByText('owner@example.invalid（本机账号）')).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: '刷新账号状态' }));
    await waitFor(() => expect(actions.getAccountState).toHaveBeenCalledTimes(2));
  });

  it('opens the logout confirmation when both the logout port and the confirmation exist', async () => {
    const onAskLogout = vi.fn();
    renderWithNotifications(<Page accountActions={signedIn({ logoutAccount: vi.fn() })} section="account" onAskLogout={onAskLogout} />);
    await userEvent.setup().click(await screen.findByRole('button', { name: '退出本机登录' }));
    expect(onAskLogout).toHaveBeenCalledTimes(1);
  });

  it('offers no 退出本机登录 without the logout port', async () => {
    renderWithNotifications(<Page accountActions={signedIn()} section="account" onAskLogout={vi.fn()} />);
    expect(await screen.findByText('owner@example.invalid（本机账号）')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '退出本机登录' })).toBeNull();
  });
});
