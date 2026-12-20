/**
 * Decision record (first-use onboarding, #522 F01-F04 B01-B03, 2026-12-12):
 * - Pure data and state derivation for the first-use setup flow. Steps and device
 *   readiness come strictly from the real account/device snapshot; nothing invents
 *   credentials, login files, installation state, progress timers or engine bindings.
 * - Update (本机模型账号, journey M1–M3, #1521, 2026-12-20): the third step is 本机模型账号, not
 *   「接入引擎」. The harness and auth-mode choices left this flow: accounts are added by provider, and a
 *   harness is chosen per Agent. The Pi guide data stays for the guide dialog.
 * - Official Pi link references carry only host/path labels without absolute URLs so
 *   GUI request-path rules stay intact; validated external URLs may be injected by a host.
 */
import type { StepDefinition } from '../../components/primitives';
import type { AccountActionResult, DeviceActionResult } from '../../features/account';

export type FirstUseStepId = 'account' | 'device' | 'accounts';
export type PiOfficialLinkId = 'home' | 'quickstart';

export interface PiOfficialLink {
  readonly id: PiOfficialLinkId;
  readonly label: string;
  readonly hostLabel: string;
  readonly unavailableSubject: string;
}

export interface FirstUseExternalLinks {
  readonly piHome?: string;
  readonly piQuickstart?: string;
}

export const PI_OFFICIAL_LINKS: readonly PiOfficialLink[] = [
  {
    id: 'home',
    label: 'Pi 官网',
    hostLabel: 'pi.dev',
    unavailableSubject: '打开 Pi 官网',
  },
  {
    id: 'quickstart',
    label: '安装指南',
    hostLabel: 'docs.pi.dev/latest/quickstart',
    unavailableSubject: '打开安装指南',
  },
];

export const PI_GUIDE_STEPS: readonly string[] = [
  '从 Pi 官网（pi.dev）进入安装指南（docs.pi.dev/latest/quickstart），在这台电脑上安装 Pi。',
  '启动 Pi，输入 /login，按提示连接模型服务。',
  '在 Pi 中发送一条消息。收到回复后，回到 mobe，点击「使用 Pi」。',
];

export const SIGNED_OUT_STEPS: readonly StepDefinition[] = [
  { id: 'account', label: '账号登录', status: 'active' },
  { id: 'device', label: '设备准备', status: 'pending' },
  { id: 'accounts', label: '本机模型账号', status: 'pending' },
];

export interface FirstUseProgress {
  readonly currentId: FirstUseStepId;
  readonly steps: readonly StepDefinition[];
}

export function deriveFirstUseProgress(input: {
  readonly account: AccountActionResult;
  readonly device: DeviceActionResult;
  readonly deviceBusy: boolean;
  readonly inspectingDevice: boolean;
}): FirstUseProgress | null {
  if (input.account.status === 'unauthenticated') {
    return { currentId: 'account', steps: SIGNED_OUT_STEPS };
  }
  if (input.account.status !== 'authenticated') {
    return null;
  }
  const deviceStatus: StepDefinition['status'] = input.deviceBusy
    ? 'active'
    : input.device.status === 'ready'
      ? 'completed'
      : input.device.status === 'failed'
        ? 'failed'
        : input.device.status === 'unknown' || input.device.status === 'unavailable'
          ? 'blocked'
          : 'active';
  const accountsOpen = !input.deviceBusy && input.device.status === 'ready';
  const accountsStatus: StepDefinition['status'] = accountsOpen ? 'active' : 'pending';
  const currentId: FirstUseStepId = !accountsOpen || input.inspectingDevice ? 'device' : 'accounts';
  return {
    currentId,
    steps: [
      { id: 'account', label: '账号登录', status: 'completed' },
      { id: 'device', label: '设备准备', status: deviceStatus },
      { id: 'accounts', label: '本机模型账号', status: accountsStatus },
    ],
  };
}
