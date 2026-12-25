/**
 * Decision record (GUI rework P4 layer D, 2026-12-09; P4-plan §1.2, §2.1a; first-use onboarding 2026-12-12):
 * - Content only: the route wraps it in ShellPage with `model.title` and, on a sub-page, a back control to the
 *   list. The view never builds a back button of its own.
 * - The list is grouped rows that open a section; a row's current value sits at its end. Sub-pages render one
 *   thing each: the name form, the appearance choice, or the account facts with 退出本机登录.
 * - The sign-in block heads the list when the model carries one; while a login runs only its progress shows.
 * - Optional `onboarding` slot lets the route compose first-use progress and engine guidance inside the list
 *   without coupling the account feature to `app/`. Each region links its landmark to a visible heading via
 *   `aria-labelledby` for desktop and phone screen-reader navigation.
 * - Login expiry (#2671, 2026-12-24): `SignIn` renders the optional `status.detail` line below `status.text` when
 *   present, leaving non-expired sign-in DOM untouched.
 */
import { useId, type ReactNode } from 'react';
import { Avatar } from '../../../../components/avatar';
import { Button, ErrorState, Field, Icon, ListRow, LoadingState, Notice } from '../../../../components/primitives';
import { AccountProgressPanel } from '../AccountProgressPanel';
import type {
  AccountModel,
  DisplayNameModel,
  SettingsGroupModel,
  SignInModel,
  UserSettingsActions,
  UserSettingsViewModel,
} from './user-settings-view-model';

export interface UserSettingsViewProps {
  readonly model: UserSettingsViewModel;
  readonly actions: UserSettingsActions;
  readonly onboarding?: ReactNode;
}

function Groups({ groups, actions }: { readonly groups: readonly SettingsGroupModel[]; readonly actions: UserSettingsActions }) {
  const baseId = useId();
  return (
    <>
      {groups.map((group, index) => {
        const headingId = `${baseId}-group-${index}`;
        return (
          <section key={group.title} className="user-settings__group" aria-labelledby={headingId}>
            <h2 id={headingId} className="user-settings__heading">{group.title}</h2>
            <ul className="user-settings__rows">
              {group.rows.map((row) => (
                <li key={row.id}>
                  <ListRow
                    title={row.label}
                    leading={row.avatar ? <Avatar subject={row.avatar} size={32} decorative /> : undefined}
                    trailing={row.value ? <span className="user-settings__value">{row.value}</span> : undefined}
                    onClick={row.id === 'avatar' ? actions.onOpenAvatar : () => actions.onOpenSection(row.id as Exclude<typeof row.id, 'avatar'>)}
                  />
                </li>
              ))}
            </ul>
          </section>
        );
      })}
    </>
  );
}

function DisplayNameForm({ form, actions }: { readonly form: DisplayNameModel; readonly actions: UserSettingsActions }) {
  if (form.status === 'loading') return <LoadingState title="正在读取显示名称" />;
  if (form.status === 'failed') {
    return <ErrorState title="显示名称读取失败" message="这次没有拿到当前名字，请重试。" retryable retryLabel="重试" onRetry={actions.onRetryProfile} />;
  }
  return (
    <form
      className="user-settings__form"
      onSubmit={(event) => {
        event.preventDefault();
        actions.onSaveName();
      }}
    >
      <Field label="显示名称" htmlFor="user-settings-display-name" hint="在组织里显示的名字" {...(form.error ? { error: form.error } : {})}>
        <input
          id="user-settings-display-name"
          value={form.draft}
          disabled={form.saving || form.needsCheck}
          autoComplete="nickname"
          onChange={(event) => actions.onChangeName(event.target.value)}
        />
      </Field>
      {form.notice ? <Notice tone="info" role="status">{form.notice}</Notice> : null}
      <div className="user-settings__actions">
        {form.needsCheck
          ? <Button type="button" variant="primary" disabled={form.saving} onClick={actions.onRetryProfile}>重新核对</Button>
          : <Button type="submit" variant="primary" disabled={form.saving}>{form.saving ? '正在保存…' : '保存'}</Button>}
      </div>
    </form>
  );
}

function Appearance({ model, actions }: UserSettingsViewProps) {
  return (
    <div role="radiogroup" aria-label="外观" className="user-settings__choices">
      {model.appearance.map((option) => (
        <label key={option.id} className="user-settings__choice">
          <input
            type="radio"
            name="user-settings-appearance"
            value={option.id}
            checked={option.checked}
            onChange={() => actions.onChooseTheme(option.id)}
          />
          <span>{option.label}</span>
        </label>
      ))}
    </div>
  );
}

function Account({ account, actions }: { readonly account: AccountModel; readonly actions: UserSettingsActions }) {
  if (account.status === 'loading') return <LoadingState title="正在读取账号" />;
  if (account.status === 'unconfirmed') {
    return (
      <ErrorState
        title="账号状态未确认"
        message={account.message ?? '这次没有读到账号状态，可以刷新再看。'}
        retryable
        retryLabel="刷新账号状态"
        onRetry={actions.onRefreshAccount}
      />
    );
  }
  return (
    <>
      <dl className="user-settings__facts">
        {account.rows.map((row) => (
          <div key={row.label}>
            <dt>{row.label}</dt>
            <dd>{row.value}</dd>
          </div>
        ))}
      </dl>
      <div className="user-settings__actions">
        {actions.onAskLogout ? (
          <Button variant="secondary" disabled={account.logoutBusy} onClick={actions.onAskLogout}>退出本机登录</Button>
        ) : null}
        <Button variant="text" size="compact" leadingIcon={<Icon name="arrow-clockwise" />} disabled={account.refreshing} onClick={actions.onRefreshAccount}>
          刷新账号状态
        </Button>
      </div>
    </>
  );
}

function SignIn({ signIn, actions }: { readonly signIn: SignInModel; readonly actions: UserSettingsActions }) {
  const headingId = useId();
  return (
    <section className="user-settings__group user-settings__sign-in" aria-labelledby={headingId}>
      <h2 id={headingId} className="user-settings__heading">账号登录</h2>
      {signIn.signingIn ? null : (
        <>
          {signIn.loading ? <LoadingState title="正在读取账号状态" /> : null}
          {signIn.status?.tone === 'status' ? <p role="status">{signIn.status.text}</p> : null}
          {signIn.status?.detail ? <p className="user-settings__detail">{signIn.status.detail}</p> : null}
          {signIn.status?.tone === 'error' ? <ErrorState message={signIn.status.text} /> : null}
          <div className="user-settings__actions">
            {signIn.canLogin ? <Button variant="primary" disabled={signIn.loginBlocked} onClick={actions.onSignIn}>登录 mobe</Button> : null}
            <Button variant="text" size="compact" leadingIcon={<Icon name="arrow-clockwise" />} disabled={signIn.busy} onClick={actions.onRefreshAccount}>
              刷新账号状态
            </Button>
            {signIn.cancellable ? <Button onClick={actions.onCancelSignIn}>取消授权</Button> : null}
          </div>
        </>
      )}
      <AccountProgressPanel
        progress={signIn.progress}
        active={signIn.active}
        authorizing={signIn.signingIn}
        cancelLabel="取消授权"
        canRetryWarnings={false}
        onCancel={actions.onCancelSignIn}
        onRetry={actions.onSignIn}
        {...(actions.onOpenAuthorization ? { onOpenAuthorization: actions.onOpenAuthorization } : {})}
      />
    </section>
  );
}

export function UserSettingsView({ model, actions, onboarding }: UserSettingsViewProps) {
  return (
    <div className="user-settings">
      {model.section === 'list' && onboarding ? onboarding : null}
      {model.signIn ? <SignIn signIn={model.signIn} actions={actions} /> : null}
      {model.section === 'list' || model.section === 'profile' ? <Groups groups={model.groups} actions={actions} /> : null}
      {model.section === 'display-name' && model.displayName ? <DisplayNameForm form={model.displayName} actions={actions} /> : null}
      {model.section === 'appearance' ? <Appearance model={model} actions={actions} /> : null}
      {model.section === 'account' && model.account ? <Account account={model.account} actions={actions} /> : null}
    </div>
  );
}
