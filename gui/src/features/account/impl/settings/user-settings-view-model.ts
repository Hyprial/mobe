/**
 * Decision record (GUI rework P4 layer D, 2026-12-09; P4-plan §1.2; owner items 27–29):
 * - 用户设置 is one route with sections: the list, 个人资料, 显示名称, 外观 and 账号与登录. 语言与时区 is not rendered
 *   (owner item 29: no i18n); a route naming it, or naming a section whose row is not offered, shows the list.
 * - A row exists only when what it opens works: 更换头像 needs the avatar page, 显示名称 needs both profile
 *   methods, 账号与登录 needs a signed-in account. 外观 is always there, so the page renders even unconnected.
 * - No 登录方式 row (owner item 28) and no account-sync footer (owner item 27: the theme is stored on this machine).
 * - The machine row appears only when the device list names the current device.
 * - Sign-in stays on this page (2026-12-09, deviation from P4-plan §2.1a): the shell's 「去登录」 on a protected page
 *   leads here, and the login section the plan deleted was the only sign-in control. Signed out or unconfirmed,
 *   with an account read or a login action, the list opens with the account status (an unknown receipt shows
 *   its own message, never as signed in), 刷新账号状态, 登录 mobe when there is a login action, and the progress.
 *   The 账号与登录 row is for a signed-in account, or an unconfirmed one that has no sign-in block.
 * - A status read refused before dispatch shows no status line and no error; a dispatched failure shows its
 *   message, or 「暂时无法读取账号信息，请刷新重试。」 when it has none, as the deleted section did.
 * - 账号与登录 also offers 刷新账号状态: after an unknown logout only a fresh read clears the inspect latch.
 * - Login expiry (#2671, 2026-12-24; copy narrowed 2026-12-28): `SignInModel.status` carries an optional
 *   `detail` line so an expired authenticated session can display 「登录已失效，请重新登录」 and the narrowed
 *   account/organization recovery detail in the existing sign-in block while keeping the signed-in rows intact.
 */
import type { AvatarSubject, MobeLook } from '../../../../components/avatar';
import type { AuthOpenResult } from '../../../../platform/auth';
import type { AccountProgress } from '../account-types';

export type ThemeChoice = 'light' | 'dark' | 'system';
export type UserSettingsSection = 'profile' | 'display-name' | 'appearance' | 'account';
type RouteSection = UserSettingsSection | 'language';

export const THEME_LABELS: Readonly<Record<ThemeChoice, string>> = { light: '浅色', dark: '深色', system: '跟随系统' };
const THEME_ORDER: readonly ThemeChoice[] = ['light', 'dark', 'system'];

export type AccountState =
  | { readonly kind: 'loading' }
  | { readonly kind: 'signed-in'; readonly name: string }
  | { readonly kind: 'signed-out' }
  | { readonly kind: 'unconfirmed'; readonly message: string | null };

export type ProfileState =
  | { readonly kind: 'declined' }
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly displayName: string | null; readonly revision: number }
  | { readonly kind: 'failed' };

export interface NameForm {
  readonly needsCheck?: boolean;
  readonly draft: string;
  readonly saving: boolean;
  readonly error: string | null;
  readonly notice: string | null;
}

export interface SignInModel {
  readonly loading: boolean;
  readonly confirmedSignedOut?: boolean;
  readonly status: { readonly tone: 'status' | 'error'; readonly text: string; readonly detail?: string } | null;
  readonly canLogin: boolean;
  readonly signingIn: boolean;
  readonly busy: boolean;
  readonly loginBlocked: boolean;
  readonly cancellable: boolean;
  readonly progress: AccountProgress | null;
  readonly active: boolean;
}

export interface UserSettingsInput {
  readonly section: RouteSection | undefined;
  readonly account: AccountState;
  readonly canChangeAvatar: boolean;
  readonly avatar: { readonly look: MobeLook | null; readonly image: string | null } | null;
  readonly profile: ProfileState | null;
  readonly canEditName: boolean;
  readonly form: NameForm;
  readonly theme: ThemeChoice;
  readonly deviceName: string | null;
  readonly localDeviceId?: string | null;
  readonly canLogout: boolean;
  readonly logoutBusy: boolean;
  readonly accountBusy: boolean;
  readonly signIn: SignInModel | null;
}

export interface SettingsRowModel {
  readonly id: 'avatar' | UserSettingsSection;
  readonly label: string;
  readonly value: string | null;
  readonly avatar?: AvatarSubject;
}

export interface SettingsGroupModel {
  readonly title: string;
  readonly rows: readonly SettingsRowModel[];
}

export interface DisplayNameModel extends NameForm {
  readonly status: ProfileState['kind'];
}

export interface AccountModel {
  readonly status: 'loading' | 'ready' | 'unconfirmed';
  readonly message: string | null;
  readonly refreshing: boolean;
  readonly rows: readonly { readonly label: string; readonly value: string }[];
  readonly canLogout: boolean;
  readonly logoutBusy: boolean;
}

export interface UserSettingsViewModel {
  readonly section: 'list' | UserSettingsSection;
  readonly title: string;
  readonly groups: readonly SettingsGroupModel[];
  readonly displayName: DisplayNameModel | null;
  readonly appearance: readonly { readonly id: ThemeChoice; readonly label: string; readonly checked: boolean }[];
  readonly account: AccountModel | null;
  readonly signIn: SignInModel | null;
}

export interface UserSettingsActions {
  readonly onOpenSection: (section: UserSettingsSection) => void;
  readonly onOpenAvatar?: () => void;
  readonly onChangeName: (value: string) => void;
  readonly onSaveName: () => void;
  readonly onRetryProfile: () => void;
  readonly onChooseTheme: (theme: ThemeChoice) => void;
  readonly onRefreshAccount: () => void;
  readonly onAskLogout?: () => void;
  readonly onSignIn: () => void;
  readonly onCancelSignIn: () => void;
  readonly onOpenAuthorization?: () => Promise<AuthOpenResult>;
}

const TITLES: Readonly<Record<'list' | UserSettingsSection, string>> = {
  list: '用户设置',
  profile: '个人资料',
  'display-name': '显示名称',
  appearance: '外观',
  account: '账号与登录',
};

function profileRows(input: UserSettingsInput): SettingsRowModel[] {
  const rows: SettingsRowModel[] = [];
  if (input.canChangeAvatar) {
    const name = input.account.kind === 'signed-in' ? input.account.name : '我';
    const avatar: AvatarSubject = { kind: 'person', name, look: input.avatar?.look ?? null, image: input.avatar?.image ?? null };
    rows.push({ id: 'avatar', label: '更换头像', value: null, avatar });
  }
  if (input.profile && input.canEditName) {
    const value = input.profile.kind === 'ready' ? input.profile.displayName : null;
    rows.push({ id: 'display-name', label: '显示名称', value: value ?? (input.profile.kind === 'ready' ? '未设置' : null) });
  }
  return rows;
}

function listGroups(input: UserSettingsInput): SettingsGroupModel[] {
  const groups: SettingsGroupModel[] = [];
  const profile = profileRows(input);
  if (profile.length > 0) groups.push({ title: '个人资料', rows: profile });
  groups.push({ title: '偏好', rows: [{ id: 'appearance', label: '外观', value: THEME_LABELS[input.theme] }] });
  if (input.account.kind === 'signed-in' || (input.account.kind === 'unconfirmed' && !input.signIn)) {
    groups.push({ title: '账号', rows: [{ id: 'account', label: '账号与登录', value: null }] });
  }
  return groups;
}

function offered(input: UserSettingsInput, section: RouteSection | undefined): 'list' | UserSettingsSection {
  if (section === undefined || section === 'language') return 'list';
  if (section === 'appearance') return section;
  if (section === 'profile') return profileRows(input).length > 0 ? section : 'list';
  if (section === 'display-name') return input.profile && input.canEditName ? section : 'list';
  return input.account.kind === 'signed-in' || input.account.kind === 'unconfirmed' ? section : 'list';
}

function displayNameModel(input: UserSettingsInput): DisplayNameModel | null {
  if (!input.profile || !input.canEditName) return null;
  return { status: input.profile.kind, ...input.form };
}

function accountModel(input: UserSettingsInput): AccountModel | null {
  const account = input.account;
  if (account.kind === 'signed-out') return null;
  const common = { refreshing: input.accountBusy, logoutBusy: input.logoutBusy };
  if (account.kind === 'loading') return { status: 'loading', message: null, rows: [], canLogout: false, ...common };
  if (account.kind === 'unconfirmed') {
    return { status: 'unconfirmed', message: account.message, rows: [], canLogout: false, ...common };
  }
  const rows = [{ label: '账号', value: `${account.name}（本机账号）` }];
  if (input.deviceName) rows.push({ label: '这台机器', value: `${input.deviceName} · 在线` });
  if (input.localDeviceId) rows.push({ label: '本机标识', value: input.localDeviceId });
  return { status: 'ready', message: null, rows, canLogout: input.canLogout, ...common };
}

export function validateDisplayName(value: string): string | null {
  const name = value.trim();
  if (name.length === 0) return '显示名称不能为空。';
  if (Array.from(name).length > 64) return '显示名称最多 64 个字。';
  if (/[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(name)) return '显示名称不能包含换行或控制字符。';
  return null;
}

export function toUserSettingsViewModel(input: UserSettingsInput): UserSettingsViewModel {
  const section = offered(input, input.section);
  const groups = listGroups(input);
  return {
    section,
    title: TITLES[section],
    groups: section === 'profile' ? groups.filter((group) => group.title === '个人资料') : groups,
    displayName: displayNameModel(input),
    appearance: THEME_ORDER.map((id) => ({ id, label: THEME_LABELS[id], checked: id === input.theme })),
    account: accountModel(input),
    signIn: section === 'list' ? input.signIn : null,
  };
}
