/**
 * Decision record (first-use onboarding, #522 F01-F04 B01-B03, 2026-12-12):
 * - Harness options and guidance used in AI settings.
 * - Official Pi link references carry only host/path labels without absolute URLs so
 *   GUI request-path rules stay intact; validated external URLs may be injected by a host.
 */
export type FirstUseHarnessId = 'codex' | 'claude-code' | 'pi' | 'antigravity';
export type FirstUseAuthMode = 'key' | 'account';
export type PiOfficialLinkId = 'home' | 'quickstart';

export interface FirstUseHarnessOption {
  readonly id: FirstUseHarnessId;
  readonly label: string;
  readonly keyGuidance: string;
  readonly accountGuidance: string;
}

export interface FirstUseAuthModeOption {
  readonly id: FirstUseAuthMode;
  readonly label: string;
}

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

export const FIRST_USE_HARNESSES: readonly FirstUseHarnessOption[] = [
  {
    id: 'codex',
    label: 'Codex',
    keyGuidance: '在当前设备的「模型服务商 Key」中添加 DeepSeek 或 mobe 服务商密钥，再在对应 Agent 中选择 Codex。',
    accountGuidance: '在当前设备的「模型服务商 Key」中完成对应服务商账号授权，或先在本地 Codex 完成登录后核对设备配置。',
  },
  {
    id: 'claude-code',
    label: 'Claude Code',
    keyGuidance: '在当前设备的「模型服务商 Key」中添加 Anthropic、DeepSeek 或 mobe 服务商密钥，再在对应 Agent 中选择 Claude Code。',
    accountGuidance: '在当前设备的「模型服务商 Key」中发起对应服务商账号授权，或先在本地 Claude Code 登录后核对设备配置。',
  },
  {
    id: 'pi',
    label: 'Pi',
    keyGuidance: '在当前设备的「模型服务商 Key」中添加 OpenAI、Anthropic、DeepSeek、Kimi Coding 或 Moonshot AI 密钥，再在对应 Agent 中选择 Pi。',
    accountGuidance: '在本地 Pi 中运行 /login 连接模型服务，或通过当前设备的「模型服务商 Key」发起对应服务商账号授权。',
  },
  {
    id: 'antigravity',
    label: 'Antigravity',
    keyGuidance: '在当前设备的「模型服务商 Key」中添加 Google 服务商密钥，再在对应 Agent 中选择 Antigravity。',
    accountGuidance: '在当前设备的「模型服务商 Key」中发起 Google 服务商账号授权，或先在本地 Antigravity 完成登录后核对设备配置。',
  },
];

export const FIRST_USE_AUTH_MODES: readonly FirstUseAuthModeOption[] = [
  { id: 'key', label: 'API key' },
  { id: 'account', label: '账号登录' },
];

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

export function harnessOptionById(id: FirstUseHarnessId): FirstUseHarnessOption {
  return FIRST_USE_HARNESSES.find((item) => item.id === id) ?? FIRST_USE_HARNESSES[0]!;
}

export function authModeLabel(mode: FirstUseAuthMode): string {
  return mode === 'key' ? 'API key' : '账号登录';
}
