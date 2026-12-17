/*
 * Decision record (GUI rework P4 layer D, 2026-12-09): the 用户设置 view model is a pure function, so the row
 * rules (a row exists only when what it opens works), the section fallback and the name validation are pinned
 * here without rendering. Rendering and the write outcomes are pinned in user-settings-controller.test.tsx.
 */
import { describe, expect, it } from 'vitest';
import { toUserSettingsViewModel, validateDisplayName } from '../../../../src/features/account';

type Input = Parameters<typeof toUserSettingsViewModel>[0];
type Model = ReturnType<typeof toUserSettingsViewModel>;

const SIGN_IN: NonNullable<Input['signIn']> = {
  loading: false,
  status: { tone: 'status', text: '未登录' },
  canLogin: true,
  signingIn: false,
  busy: false,
  loginBlocked: false,
  cancellable: false,
  progress: null,
  active: false,
};

function input(overrides: Partial<Input> = {}): Input {
  return {
    section: undefined,
    account: { kind: 'signed-in', name: 'owner@example.invalid' },
    canChangeAvatar: false,
    avatar: null,
    profile: null,
    canEditName: false,
    form: { draft: '', saving: false, error: null, notice: null },
    theme: 'system',
    deviceName: null,
    canLogout: true,
    logoutBusy: false,
    accountBusy: false,
    signIn: null,
    ...overrides,
  };
}

const rows = (model: Model) => model.groups.flatMap((group) => group.rows.map((row) => `${group.title}/${row.id}`));

describe('user settings view model', () => {
  it('offers only 外观 and 账号与登录 to a signed-in account with no profile or avatar port', () => {
    const model = toUserSettingsViewModel(input());
    expect(model.section).toBe('list');
    expect(model.title).toBe('用户设置');
    expect(rows(model)).toEqual(['偏好/appearance', '账号/account']);
    expect(model.groups[0]!.rows[0]!.value).toBe('跟随系统');
    expect(model.displayName).toBeNull();
  });

  it('offers 显示名称 only when both profile methods exist, with the daemon value or 未设置', () => {
    const ready = { kind: 'ready' as const, displayName: 'Ada', revision: 2 };
    expect(rows(toUserSettingsViewModel(input({ profile: ready, canEditName: false })))).not.toContain('个人资料/display-name');
    const named = toUserSettingsViewModel(input({ profile: ready, canEditName: true }));
    expect(named.groups[0]).toEqual({ title: '个人资料', rows: [{ id: 'display-name', label: '显示名称', value: 'Ada' }] });
    const unset = toUserSettingsViewModel(input({ profile: { ...ready, displayName: null }, canEditName: true }));
    expect(unset.groups[0]!.rows[0]!.value).toBe('未设置');
    const loading = toUserSettingsViewModel(input({ profile: { kind: 'loading' }, canEditName: true }));
    expect(loading.groups[0]!.rows[0]!.value).toBeNull();
  });

  it('offers 更换头像 only with the avatar page, named after the signed-in account', () => {
    expect(rows(toUserSettingsViewModel(input()))).not.toContain('个人资料/avatar');
    const model = toUserSettingsViewModel(input({ canChangeAvatar: true, avatar: { look: null, image: 'data:image/png;base64,AA' } }));
    expect(model.groups[0]!.rows[0]).toMatchObject({
      id: 'avatar',
      label: '更换头像',
      avatar: { kind: 'person', name: 'owner@example.invalid', look: null, image: 'data:image/png;base64,AA' },
    });
  });

  it('shows the list for a section that is not offered, and never renders 语言与时区', () => {
    expect(toUserSettingsViewModel(input({ section: 'language' })).section).toBe('list');
    expect(toUserSettingsViewModel(input({ section: 'display-name' })).section).toBe('list');
    expect(toUserSettingsViewModel(input({ section: 'profile' })).section).toBe('list');
    expect(toUserSettingsViewModel(input({ section: 'account', account: { kind: 'signed-out' } })).section).toBe('list');
    expect(toUserSettingsViewModel(input({ section: 'appearance', account: { kind: 'signed-out' } })).section).toBe('appearance');
    expect(toUserSettingsViewModel(input({ section: 'account' })).title).toBe('账号与登录');
  });

  it('shows only the 个人资料 group on the profile sub-page', () => {
    const model = toUserSettingsViewModel(input({ section: 'profile', canChangeAvatar: true }));
    expect(model.section).toBe('profile');
    expect(model.groups.map((group) => group.title)).toEqual(['个人资料']);
  });

  it('keeps the 账号 row for a signed-in account, or an unconfirmed one without a sign-in block', () => {
    expect(rows(toUserSettingsViewModel(input({ account: { kind: 'signed-out' }, signIn: SIGN_IN })))).not.toContain('账号/account');
    const unconfirmed = { kind: 'unconfirmed' as const, message: '未收到登录结果，请刷新账号状态。' };
    expect(rows(toUserSettingsViewModel(input({ account: unconfirmed, signIn: SIGN_IN })))).not.toContain('账号/account');
    expect(rows(toUserSettingsViewModel(input({ account: unconfirmed })))).toContain('账号/account');
  });

  it('carries the sign-in block on the list only', () => {
    const signedOut = { account: { kind: 'signed-out' as const }, signIn: SIGN_IN };
    expect(toUserSettingsViewModel(input(signedOut)).signIn).toBe(SIGN_IN);
    expect(toUserSettingsViewModel(input({ ...signedOut, section: 'appearance' })).signIn).toBeNull();
  });

  it('lists the account facts, the machine only when the device list names it, and passes the logout gate', () => {
    expect(toUserSettingsViewModel(input()).account).toEqual({
      status: 'ready', message: null, refreshing: false, logoutBusy: false, canLogout: true,
      rows: [{ label: '账号', value: 'owner@example.invalid（本机账号）' }],
    });
    const named = toUserSettingsViewModel(input({ deviceName: 'studio', canLogout: false, accountBusy: true }));
    expect(named.account?.rows).toContainEqual({ label: '这台机器', value: 'studio · 在线' });
    expect(named.account).toMatchObject({ canLogout: false, refreshing: true });
    expect(toUserSettingsViewModel(input({ account: { kind: 'signed-out' } })).account).toBeNull();
    expect(toUserSettingsViewModel(input({ account: { kind: 'unconfirmed', message: 'x' } })).account)
      .toMatchObject({ status: 'unconfirmed', message: 'x', rows: [], canLogout: false });
  });

  it('marks the chosen theme', () => {
    const model = toUserSettingsViewModel(input({ theme: 'dark' }));
    expect(model.appearance).toEqual([
      { id: 'light', label: '浅色', checked: false },
      { id: 'dark', label: '深色', checked: true },
      { id: 'system', label: '跟随系统', checked: false },
    ]);
  });

  it('counts Unicode characters like the contract and rejects control characters', () => {
    expect(validateDisplayName('🐬'.repeat(64))).toBeNull();
    expect(validateDisplayName('🐬'.repeat(65))).toBe('显示名称最多 64 个字。');
    for (const value of ['a\nb', 'a\u0000b', 'a\u2028b', 'a\ud800b']) {
      expect(validateDisplayName(value)).toBe('显示名称不能包含换行或控制字符。');
    }
  });

  it('validates the trimmed name: not empty, at most 64 characters', () => {
    expect(validateDisplayName('   ')).toBe('显示名称不能为空。');
    expect(validateDisplayName('a'.repeat(65))).toBe('显示名称最多 64 个字。');
    expect(validateDisplayName(` ${'a'.repeat(64)} `)).toBeNull();
  });
});
