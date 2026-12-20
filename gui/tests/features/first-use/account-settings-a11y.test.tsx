/**
 * Accessibility and responsive CSS contract tests for account settings and first-use
 * across desktop and 390x844 phone viewports, while preserving profile/name/avatar hooks.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import {
  UserSettingsView,
  useUserSettingsController,
  type AccountActions,
  type ThemeChoice,
  type UserProfileApis,
} from '../../../src/features/account';
import { renderWithNotifications } from '../../support/notify-harness';

function SettingsHarness({
  accountActions,
  profile,
  onOpenAvatar,
}: {
  readonly accountActions: AccountActions;
  readonly profile?: UserProfileApis;
  readonly onOpenAvatar?: () => void;
}) {
  const { model, actions } = useUserSettingsController({
    section: undefined,
    accountActions,
    connected: true,
    profile,
    theme: 'system' as ThemeChoice,
    onChooseTheme: vi.fn(),
    deviceName: 'studio',
    onOpenSection: vi.fn(),
    ...(onOpenAvatar ? { onOpenAvatar, avatar: { look: null, image: null } } : {}),
  });
  return <UserSettingsView model={model} actions={actions} />;
}

describe('account settings accessibility & responsive contracts', () => {
  it('exposes an accessible heading inside the sign-in region for screen readers', async () => {
    renderWithNotifications(
      <SettingsHarness
        accountActions={{
          getAccountState: vi.fn(async () => ({
            account: { status: 'unauthenticated' as const },
            device: { status: 'not-ready' as const },
          })),
          authenticateAccount: vi.fn(),
        }}
      />,
    );

    const region = await screen.findByRole('region', { name: '账号登录' });
    expect(within(region).getByRole('heading', { level: 2, name: '账号登录' })).toBeInTheDocument();
  });

  it('preserves profile display-name and avatar hooks alongside settings groups', async () => {
    const user = userEvent.setup();
    const onOpenAvatar = vi.fn();
    renderWithNotifications(
      <SettingsHarness
        accountActions={{
          getAccountState: vi.fn(async () => ({
            account: { status: 'authenticated' as const, owner: 'ada@example.invalid' },
            device: { status: 'ready' as const },
          })),
        }}
        profile={{
          get: vi.fn(async () => ({ displayName: 'Ada', revision: 1 })),
          set: vi.fn(async (displayName: string) => ({ displayName, revision: 2 })),
        }}
        onOpenAvatar={onOpenAvatar}
      />,
    );

    const profileRegion = await screen.findByRole('region', { name: '个人资料' });
    expect(within(profileRegion).getByRole('button', { name: /更换头像/ })).toBeInTheDocument();
    expect(within(profileRegion).getByRole('button', { name: /显示名称/ })).toHaveTextContent('Ada');
    await user.click(within(profileRegion).getByRole('button', { name: /更换头像/ }));
    expect(onOpenAvatar).toHaveBeenCalledTimes(1);
  });

  it('provides phone-width responsive rules, safe-area padding, focus styling and reduced-motion rules', () => {
    const settingsCss = readFileSync(
      resolve(process.cwd(), 'src/features/account/impl/settings/user-settings.css'),
      'utf8',
    );
    const firstUseCss = readFileSync(
      resolve(process.cwd(), 'src/app/first-use/first-use.css'),
      'utf8',
    );
    const shellCss = readFileSync(
      resolve(process.cwd(), 'src/components/shell/shell.css'),
      'utf8',
    );
    const tokensCss = readFileSync(
      resolve(process.cwd(), 'src/styles/tokens.css'),
      'utf8',
    );

    expect(settingsCss).toContain('.user-settings--page');
    expect(settingsCss).toContain('padding-inline: var(--ui-page-gutter);');
    expect(shellCss).toContain('padding: 0 var(--ui-page-gutter) var(--ui-space-6);');
    expect(tokensCss).toContain('--ui-page-gutter: var(--ui-space-6);');
    expect(tokensCss).toContain('--ui-page-gutter: var(--ui-space-3);');
    expect(settingsCss).toMatch(/@media\s*\(max-width:\s*640px\)/);
    expect(settingsCss).toContain('env(safe-area-inset-bottom');
    expect(settingsCss).toContain(':focus-visible');
    expect(settingsCss).toContain('overflow-wrap: anywhere');
    expect(settingsCss).toContain('padding: var(--ui-space-2) var(--ui-space-4);');
    expect(settingsCss).toContain('border-radius: var(--ui-radius-md);');
    expect(settingsCss).toContain('background: var(--ui-surface-muted);');
    expect(settingsCss).toContain('font-weight: var(--ui-weight-regular);');
    expect(settingsCss).toContain('text-align: end;');

    const firstUseCssBody = firstUseCss.replace(/\/\*[\s\S]*?\*\//g, '');
    expect(firstUseCssBody).toContain('.ui-card.ui-card--lg.first-use-card');
    expect(firstUseCssBody).toContain('padding-inline: 0;');
    expect(firstUseCssBody).toMatch(/@media\s*\(max-width:\s*640px\)/);
    expect(firstUseCssBody).toContain('env(safe-area-inset-bottom');
    expect(firstUseCssBody).toContain('min-width: 0');
    expect(firstUseCssBody).toContain('@media (prefers-reduced-motion: reduce)');
    expect(firstUseCssBody).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
    expect(firstUseCssBody).not.toMatch(/https?:\/\//);
  });
});
