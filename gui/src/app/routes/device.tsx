/**
 * Decision record (GUI rework P4 layer D, 2026-12-09; P4-plan §1, §2.1, §2.1a):
 * - Pages device and settings, popovers devices, logout-confirm and mobile-pairing, sidebar deviceLabel and accountIdentity.
 *   This module is the composition layer: it builds P4's ports in createPorts and hands each view its
 *   controller's {model, actions}; no view imports app/.
 * - Ports: device reads and restart, provider Keys, platform integrations, the profile and the shared avatar
 *   loader, each built from the same connection the capabilities use. A port the catalog refuses is absent and
 *   its control is not rendered.
 * - The device page exists for a signed-in account whose catalog serves at least one device read; its blocks hide
 *   by port. Signed out, or with no device read, the destination is absent and its route falls back. The four
 *   sections open only for this machine; a section named for another device, or whose port is absent, shows the
 *   device page. A route that names this machine by its id (a P5 deep link) is this machine: its section opens
 *   once the device list confirms the id is current, and nothing is drawn while that list is read. Section rows
 *   only exist for this machine, so they always navigate to the id-less section route (critic-509 M1, 2026-12-09).
 * - The devices popover declares `gatedBy: 'device'` (the shell's popover gate, P5 2026-12-09): its trigger is
 *   offered only while the device page is, so signed out or with no device read there is no trigger.
 * - A composition with a host link (the phone, #1487) keeps the device page and its popover even with no device
 *   read, so the 「电脑」 block (switch, add, disconnect) is always reachable; the popover then has no device list.
 * - 连接手机 (#1478, 2026-12-24) is offered in the devices popover on a computer whose catalog admits the pairing
 *   methods. A phone is told apart by its host-link port, not by the snapshot, which is null until the first
 *   publish. The button opens the `mobile-pairing` shell modal, which draws the device page's dialog.
 *   The phone offers no 「连接手机」, because a phone is not paired from a phone (#2429, 2026-12-24).
 * - 用户设置 is always available (the shell falls back to it), unconnected it offers only 外观.
 * - Every page and sub-page is a ShellPage. Top-level pages use the shell's back to the chat; sub-pages go back
 *   one level with their own label (返回设备页 / 返回用户设置).
 * - The sidebar name prefers the profile's display name, then the account's username or owner; the avatar comes
 *   from the shared loader under `user:<owner>`. Signed out or reading, there is no identity.
 * - 本机模型账号 (#1521, 2026-12-20): the device section and Settings → 本机 mount the same `LocalModelAccounts`
 *   surface. Settings no longer lists Agent model bindings, so this module builds no Agent port.
 */
import { useState, type ReactNode } from 'react';
import { readableName } from '../../lib/user-address';
import { Button, Dialog, Icon, ListRow } from '../../components/primitives';
import { useNotifyUnavailable } from '../../components/notifications';
import { ShellPage } from '../../components/shell';
import {
  LogoutConfirmView,
  UserSettingsView,
  createUserProfileApis,
  useAccountSettings,
  useDisplayName,
  useLogoutConfirm,
  useUserSettingsController,
  type UserProfileApis,
  type UserSettingsSection,
} from '../../features/account';
import { avatarKey, createAvatarPorts, useAvatar, type AvatarPorts } from '../../features/avatar';
import {
  PlatformsView,
  createPlatformIntegrationsApiFromClient,
  usePlatformsController,
  type PlatformIntegrationsApi,
} from '../../features/connections';
import {
  DeviceTools,
  LocalModelAccounts,
  createProviderAccountsApi,
  type ProviderAccountsApi,
} from '../../features/model';
import {
  ServicesView,
  useServicesController,
  type DeviceApisInput,
  DevicePageView,
  DevicesPopoverView,
  MobilePairingDialog,
  DiagnosticsView,
  UpdatesView,
  canOpenServices,
  createDaemonProxyApi,
  createMobilePairingApi,
  createDeviceApis,
  useCurrentDeviceMatch,
  useDeviceLabel,
  useDevicePageController,
  useDevicesController,
  useDiagnosticsController,
  useHostLink,
  useUpdatesController,
  type DaemonProxyApi,
  type MobilePairingApi,
  type DeviceApis,
  type DeviceSectionLink,
} from '../../features/settings';
import type { GuiRoute, DeviceSection } from '../../state/routes';
import { MessageLookup } from '../../features/chat-search';
import { useBackend } from '../backend';
import { useGuiCapabilities } from '../capabilities';
import { DeviceSettings } from '../first-use/DeviceSettings';
import { FirstUseSetupCard } from '../first-use';
import { usePageAvailable } from '../page-availability';
import { useTheme } from '../theme';
import { defineRouteModule, type RouteContext } from './types';

interface DevicePorts {
  readonly services: DeviceApisInput;
  readonly device: DeviceApis;
  readonly daemonProxy: DaemonProxyApi | undefined;
  readonly mobilePairing: MobilePairingApi | undefined;
  readonly providers: ProviderAccountsApi | undefined;
  readonly platforms: PlatformIntegrationsApi;
  readonly profile: UserProfileApis;
  readonly avatar: AvatarPorts;
}

type Ctx = RouteContext<DevicePorts>;
type DeviceRoute = Extract<GuiRoute, { page: 'device' }>;
type SettingsRoute = Extract<GuiRoute, { page: 'settings' }>;

const SECTION_TITLES: Readonly<Record<DeviceSectionLink, string>> = {
  'provider-keys': '本机模型账号',
  platforms: '平台接入',
  diagnostics: '运行诊断',
  updates: '服务更新与迁移记录',
};

function sectionsOf(ctx: Ctx, ports: DevicePorts): Record<DeviceSectionLink | 'services', boolean> {
  const device = ports.device;
  return {
    services: ctx.authenticated && canOpenServices(ctx.canCall),
    'provider-keys': Boolean(ports.providers),
    platforms: ctx.canCall('adapter.list'),
    diagnostics: Boolean(device.diagnostic || device.logs),
    updates: Boolean(device.autoupdate || device.steps || device.history),
  };
}

function hasDeviceRead(apis: DeviceApis): boolean {
  return Boolean(apis.devices || apis.status || apis.agents || apis.autoupdate || apis.steps || apis.history
    || apis.diagnostic || apis.logs);
}

function deviceRoute(deviceId: string | null, section?: DeviceSection): GuiRoute {
  return { page: 'device', ...(deviceId ? { deviceId } : {}), ...(section ? { section } : {}) };
}

function PlatformsSection({ api }: { readonly api: PlatformIntegrationsApi }) {
  const { model, actions } = usePlatformsController(api);
  return <PlatformsView model={model} actions={actions} />;
}

function DiagnosticsSection({ apis }: { readonly apis: DeviceApis }) {
  const { model, actions } = useDiagnosticsController(apis);
  return <DiagnosticsView model={model} actions={actions} />;
}

function UpdatesSection({ apis, application = false, local = false }: {
  readonly apis: DeviceApis; readonly application?: boolean; readonly local?: boolean;
}) {
  const { autoupdate, configureUpdate, history, steps } = apis;
  const { model, actions } = useUpdatesController(application
    ? { autoupdate, configureUpdate, ...(local ? { status: apis.status, checkUpdate: apis.checkUpdate } : {}) }
    : { autoupdate, history, steps });
  const unavailable = useNotifyUnavailable();
  return <UpdatesView model={model} actions={actions} application={application}
    onReadHistory={application || history ? undefined : () => unavailable('查看版本记录')} />;
}

function sectionBody(section: DeviceSectionLink, ports: DevicePorts, setup?: DeviceRoute['providerSetup']): ReactNode {
  if (section === 'provider-keys') return ports.providers ? <LocalModelAccounts api={ports.providers} setup={setup} /> : null;
  if (section === 'platforms') return <PlatformsSection api={ports.platforms} />;
  if (section === 'diagnostics') return <DiagnosticsSection apis={ports.device} />;
  return <UpdatesSection apis={ports.device} />;
}

function DeviceOverview({ ctx, ports, route }: { readonly ctx: Ctx; readonly ports: DevicePorts; readonly route: DeviceRoute }) {
  const unavailable = useNotifyUnavailable();
  const [showTools, setShowTools] = useState(false);
  const deviceId = route.deviceId ?? null;
  const { model, actions } = useDevicePageController({
    apis: ports.device,
    deviceId,
    sections: sectionsOf(ctx, ports),
    ...(ctx.shell.beginTransition ? { beginTransition: ctx.shell.beginTransition } : {}),
    onOpenSection: (section) => ctx.shell.navigate(deviceRoute(null, section)),
    onOpenAgent: (agentId) => ctx.shell.openPanel({ kind: 'agent', agentId }),
    onBackToDevices: () => ctx.shell.openPopover('devices'),
  });
  const provider = model.scope === 'current' && ctx.authenticated && ports.providers?.tools ? ports.providers : null;
  return (
    <ShellPage title={model.title} actions={provider && <Button size="sm" onClick={() => setShowTools(true)}>第三方依赖</Button>}>
      {provider && showTools && <Dialog open title="第三方依赖" className="device-tools-dialog" onClose={() => setShowTools(false)}
        actions={[{ label: '返回当前设备', onClick: () => setShowTools(false) }]}>
        <DeviceTools api={provider} />
      </Dialog>}
      <DevicePageView model={model} actions={actions}
        daemonProxy={ports.daemonProxy}
        mobilePairing={ctx.capabilities.hostLink ? undefined : ports.mobilePairing}
        pairingIdentity={<PairingIdentity ctx={ctx} />}
        onRestartDeclined={!ctx.canCall('daemon.restart') ? () => unavailable('重启服务') : undefined}
        onRemove={() => unavailable('移除设备')} />
    </ShellPage>
  );
}

function ServicePage({ ctx, ports, route }: { ctx: Ctx; ports: DevicePorts; route: DeviceRoute }) {
  const controller = useServicesController(ports.services, ctx.shell.currentOrgId, ctx.state.sessionIdentity);
  return <ServicesView {...controller} currentOrgId={ctx.shell.currentOrgId} providers={ports.providers}
    onBack={route.returnToProviders && ports.providers ? () => ctx.shell.navigate(deviceRoute(null, 'provider-keys')) : undefined} />;
}

function DevicePageRoute({ ctx, route }: { readonly ctx: Ctx; readonly route: DeviceRoute }) {
  const ports = ctx.ports;
  const section = route.section;
  const wanted = ports && section && section !== 'overview' && sectionsOf(ctx, ports)[section] ? section : null;
  const match = useCurrentDeviceMatch(ports?.device, wanted ? route.deviceId ?? null : null);
  if (!ports) return null;
  if (wanted && match === 'reading') return null;
  const open = match === 'current' ? wanted : null;
  if (open === 'services') return <ServicePage ctx={ctx} ports={ports} route={route} />;
  if (!open) return <DeviceOverview key={route.deviceId ?? 'current'} ctx={ctx} ports={ports} route={route} />;
  return (
    <ShellPage title={SECTION_TITLES[open]} onBack={() => ctx.shell.navigate(deviceRoute(null))} backLabel="返回设备页"
      actions={open === 'provider-keys' ? <Button size="sm" leadingIcon={<Icon name="share" size="sm" />}
        onClick={() => ctx.shell.navigate({ page: 'device', section: 'services', returnToProviders: true })}>管理服务共享</Button> : undefined}>
      {sectionBody(open, ports, route.providerSetup)}
    </ShellPage>
  );
}

function useLocalDeviceId(ctx: Ctx, session: ReturnType<typeof useAccountSettings>): string | null {
  const backend = useBackend();
  const { account, device } = session.snapshot;
  if (backend.status !== 'connected' || ctx.capabilities.hostLink || ctx.capabilities.pairedAccount
    || !session.statusLoaded || session.busy || session.logoutState?.status === 'unknown'
    || session.logoutState?.nextAction === 'inspect' || device.status !== 'ready'
    || account.status !== 'authenticated' || account.loginExpired || !account.owner?.trim()) return null;
  const { phase, principalActor, principalNode } = backend.connection.descriptor;
  return phase === 'ready' && principalActor === `user:${account.owner}` ? principalNode ?? null : null;
}

function SettingsPageRoute({ ctx, route }: { readonly ctx: Ctx; readonly route: SettingsRoute }) {
  const theme = useTheme();
  const avatarShown = usePageAvailable('avatar');
  const session = useAccountSettings(ctx.capabilities.account);
  const account = session.snapshot.account;
  const owner = account.status === 'authenticated' ? account.owner ?? account.username ?? '' : '';
  const avatar = useAvatar(ctx.ports?.avatar, avatarKey({ kind: 'user', owner }));
  const localDeviceId = useLocalDeviceId(ctx, session);
  const deviceName = useDeviceLabel(ctx.ports?.device, localDeviceId);
  const { model, actions } = useUserSettingsController({
    section: route.section === 'updates' ? undefined : route.section,
    accountActions: ctx.capabilities.account,
    connected: ctx.ports !== undefined,
    profile: ctx.ports?.profile,
    theme: theme.preference,
    onChooseTheme: theme.setPreference,
    deviceName,
    localDeviceId,
    onOpenSection: (section: UserSettingsSection) => ctx.shell.navigate({ page: 'settings', section }),
    ...(avatarShown && ctx.authenticated ? {
      onOpenAvatar: () => ctx.shell.navigate({ page: 'avatar', subject: { kind: 'user' } }),
      avatar: { look: avatar.look, image: avatar.image },
    } : {}),
    onAskLogout: () => ctx.shell.openPopover('logout-confirm'),
  });
  const sub = model.section !== 'list';
  const search = !sub && ctx.authenticated && ctx.capabilities.messageRead ? (
    <MessageLookup key={JSON.stringify([owner, ctx.shell.currentOrgId, ctx.shell.lookupMemory?.scopeKey,
      ctx.capabilities.chatSession?.generation])}
      read={ctx.capabilities.messageRead} groups={ctx.capabilities.groupChatRead} watch={ctx.capabilities.watchGroupList}
      memory={ctx.shell.lookupMemory} onOpen={(conversationId, focusMessageId) => ctx.shell.navigate({ page: 'chat', conversationId, focusMessageId })} />
  ) : null;
  const applicationSettings = !sub && ctx.authenticated && ctx.ports?.device.autoupdate ? (
    <div className="user-settings">
      <section className="user-settings__group" aria-label="应用设置">
        <h2 className="user-settings__heading">应用设置</h2>
        <ul className="user-settings__rows">
          <li><ListRow title="更新" onClick={() => ctx.shell.navigate({ page: 'settings', section: 'updates' })} /></li>
        </ul>
      </section>
    </div>
  ) : null;
  const canOpenProviderKeys = ctx.authenticated && ctx.ports !== undefined
    && hasDeviceRead(ctx.ports.device) && Boolean(ctx.ports.providers);
  const onboarding = model.section === 'list' ? (
    <FirstUseSetupCard
      account={session.snapshot.account}
      device={session.snapshot.device}
      statusLoaded={session.statusLoaded}
      busy={session.busy}
      hasDeviceInit={session.hasDeviceInit}
      deviceName={deviceName}
      canOpenProviderKeys={canOpenProviderKeys}
      {...(canOpenProviderKeys && ctx.ports?.providers?.tools ? { providerApi: ctx.ports.providers } : {})}
      onInitializeDevice={() => void session.run('device', '准备当前设备')}
      onRefreshStatus={() => void session.run('read', '核对设备状态')}
      onOpenProviderKeys={() => ctx.shell.navigate({ page: 'device', section: 'provider-keys' })}
    />
  ) : undefined;
  if (!sub && account.status === 'authenticated' && canOpenProviderKeys && ctx.ports?.providers?.tools) {
    return <DeviceSettings key={owner} api={ctx.ports.providers}>
      <UserSettingsView model={model} actions={actions} />
      {search}
      {applicationSettings}
      {onboarding}
    </DeviceSettings>;
  }
  return (
    <ShellPage
      title={model.title}
      {...(sub ? { onBack: () => ctx.shell.navigate({ page: 'settings' }), backLabel: '返回用户设置' } : {})}
    >
      <UserSettingsView model={model} actions={actions} onboarding={onboarding} />
      {search}
      {applicationSettings}
    </ShellPage>
  );
}

function SettingsRoutePage({ ctx }: { readonly ctx: Ctx & { readonly route: SettingsRoute } }) {
  const apis = ctx.ports?.device;
  if (ctx.route.section !== 'updates' || !ctx.authenticated || !apis?.autoupdate) {
    return <SettingsPageRoute ctx={ctx} route={ctx.route} />;
  }
  return (
    <ShellPage title="更新" focusTitle onBack={() => ctx.shell.navigate({ page: 'settings' })} backLabel="返回用户设置">
      <UpdatesSection apis={apis} application local={ctx.capabilities.hostLink === undefined} />
    </ShellPage>
  );
}

function phonePairing(ctx: Ctx): MobilePairingApi | undefined {
  return ctx.capabilities.hostLink === undefined ? ctx.ports?.mobilePairing : undefined;
}

function PairingIdentity({ ctx }: { readonly ctx: Ctx }) {
  const { account } = useAccountSettings(ctx.capabilities.account).snapshot;
  const name = account.status === 'authenticated' ? readableName(account.username) ?? readableName(account.owner) : null;
  const computer = useDeviceLabel(ctx.ports?.device);
  return <p dir="auto">{`电脑「${computer || '本机'}」 · 账号「${name || '暂无法核对'}」`}</p>;
}

function MobilePairingRoute({ ctx }: { readonly ctx: Ctx }) {
  const api = phonePairing(ctx);
  return api ? <MobilePairingDialog open api={api} identity={<PairingIdentity ctx={ctx} />} onClose={ctx.shell.closePopover} /> : null;
}

function DevicesPopoverRoute({ ctx, ports }: { readonly ctx: Ctx; readonly ports: DevicePorts }) {
  const unavailable = useNotifyUnavailable();
  const session = useAccountSettings(useGuiCapabilities().account);
  const localDeviceId = useLocalDeviceId(ctx, session);
  const { model, actions } = useDevicesController(ports.device, (deviceId) => {
    ctx.shell.closePopover();
    ctx.shell.navigate(deviceRoute(deviceId));
  });
  const port = ctx.capabilities.hostLink;
  const snapshot = useHostLink(port);
  const hostLink = port && snapshot ? { snapshot, actions: {
    switchTo: (targetHost: string) => { ctx.shell.closePopover(); port.switchTo(targetHost); },
    addComputer: () => { ctx.shell.closePopover(); port.addComputer(); },
    disconnect: () => { ctx.shell.closePopover(); port.disconnect(); },
  } } : null;
  return <DevicesPopoverView model={hasDeviceRead(ports.device) ? model : null} actions={actions} hostLink={hostLink}
    localDeviceId={localDeviceId}
    onConnectPhone={phonePairing(ctx) ? () => ctx.shell.openPopover('mobile-pairing') : undefined}
    onReadOthers={ports.device.devices ? undefined : () => unavailable('查看其他设备')} />;
}

function LogoutConfirmRoute({ ctx }: { readonly ctx: Ctx }) {
  const { available, model, actions } = useLogoutConfirm(ctx.capabilities.account, ctx.shell.closePopover);
  return available ? <LogoutConfirmView model={model} actions={actions} /> : null;
}

function useAccountIdentity(ctx: Ctx) {
  const session = useAccountSettings(ctx.capabilities.account);
  const displayName = useDisplayName(ctx.ports?.profile);
  const account = session.snapshot.account;
  const owner = account.status === 'authenticated' ? account.owner ?? account.username ?? '' : '';
  const avatar = useAvatar(ctx.ports?.avatar, avatarKey({ kind: 'user', owner }));
  if (account.status !== 'authenticated') return null;
  const name = displayName || account.username || account.owner;
  return name ? { name, look: avatar.look, image: avatar.image } : null;
}

export const deviceModule = defineRouteModule<DevicePorts>({
  id: 'device',
  createPorts: (input) => ({
    services: input,
    device: createDeviceApis(input),
    daemonProxy: createDaemonProxyApi(input),
    mobilePairing: createMobilePairingApi(input),
    providers: createProviderAccountsApi(input),
    platforms: createPlatformIntegrationsApiFromClient(input.client, input.methodAccess),
    profile: createUserProfileApis(input),
    avatar: createAvatarPorts(input),
  }),
  pages: {
    device: (ctx) => <DevicePageRoute ctx={ctx} route={ctx.route} />,
    settings: (ctx) => <SettingsRoutePage ctx={ctx} />,
  },
  available: {
    device: (ctx) => ctx.authenticated && ctx.ports !== undefined
      && (hasDeviceRead(ctx.ports.device) || ctx.capabilities.hostLink !== undefined),
    settings: () => true,
  },
  popovers: {
    devices: {
      render: (ctx) => (ctx.ports ? <DevicesPopoverRoute ctx={ctx} ports={ctx.ports} /> : null),
      gatedBy: 'device',
    },
    'mobile-pairing': { render: (ctx) => <MobilePairingRoute ctx={ctx} />, gatedBy: 'device' },
    'logout-confirm': (ctx) => <LogoutConfirmRoute ctx={ctx} />,
  },
  sidebar: {
    deviceLabel: (ctx) => useDeviceLabel(ctx.ports?.device),
    accountIdentity: (ctx) => useAccountIdentity(ctx),
  },
});
