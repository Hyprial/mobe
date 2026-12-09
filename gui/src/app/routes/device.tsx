/**
 * Decision record (GUI rework F, 2026-12-08; owner slice P4):
 * - Pages device and settings. F mounts the existing device and settings pages unchanged; settings also shows
 *   the shell's 外观 section so the toolbar toggle and 用户设置 share one theme state.
 * - Device availability moved here from the old shell with the same facts: hidden when it would show no card
 *   and no device status. A status is shown for a device that is not ready while the account is signed in: a
 *   recovery message, or, where the composition supplies no device initialization, the one line that says the
 *   device is not initialised yet (critic-486 M6, 2026-12-09). P4 replaces this rule with its own.
 * - 退出本机登录 from the account menu opens `logout-confirm`; F's version confirms with ConfirmDialog and calls
 *   the existing account logout. P4 replaces it with its own confirmation and receipt handling.
 * - P4 owns this file from here: devices popover, device label, account identity and its ports.
 */
import { ConfirmDialog } from '../../components/primitives';
import { useAccountSettings } from '../../features/account';
import { DevicePage } from '../../pages/DevicePage';
import { SettingsPage } from '../../pages/SettingsPage';
import { AppearanceSection } from '../shell/AppearanceSection';
import { defineRouteModule, type AvailabilityContext, type RouteContext } from './types';

function useDeviceAvailable({ capabilities, authenticated }: AvailabilityContext<undefined>): boolean {
  const account = useAccountSettings(capabilities.account);
  const hasCards = Boolean(capabilities.localManagement || capabilities.upgradeStatus || capabilities.diagnostic || capabilities.logs);
  const deviceNotReady = authenticated && account.snapshot.device.status === 'not-ready';
  const statusVisible = deviceNotReady && (Boolean(account.snapshot.device.message) || !account.hasDeviceInit);
  const statusRefused = account.snapshot.account.status === 'unavailable' && Boolean(account.snapshot.account.refusal);
  const hidden = (!hasCards && !statusVisible
      && (statusRefused || !account.hasDeviceInit || (authenticated && account.snapshot.device.status === 'ready')))
    || (!account.hasDeviceInit && account.snapshot.account.status === 'unauthenticated');
  return !hidden;
}

function LogoutConfirm({ ctx }: { readonly ctx: RouteContext<undefined> }) {
  const account = useAccountSettings(ctx.capabilities.account);
  if (!account.hasLogout) return null;
  return (
    <ConfirmDialog
      open
      title="退出本机登录"
      body="退出后本机的 daemon 继续运行，Agent 不受影响；再次登录要用同一个账号。"
      confirmLabel="退出登录"
      tone="danger"
      busy={account.busy === 'logout'}
      onCancel={ctx.shell.closePopover}
      onConfirm={() => {
        void account.logout().finally(ctx.shell.closePopover);
      }}
    />
  );
}

export const deviceModule = defineRouteModule<undefined>({
  id: 'device',
  pages: {
    device: () => <DevicePage />,
    settings: () => (
      <>
        <SettingsPage />
        <div className="settings-stack"><AppearanceSection /></div>
      </>
    ),
  },
  available: {
    device: useDeviceAvailable,
  },
  popovers: {
    'logout-confirm': (ctx) => <LogoutConfirm ctx={ctx} />,
  },
});
