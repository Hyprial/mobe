/**
 * Decision record (first-use onboarding, #522 F01-F04 B01-B03, 2026-12-12):
 * - Cohesive first-use progress, real device readiness check, and AI engine guidance
 *   composed on the settings landing list. Unconfirmed accounts render nothing here so
 *   error and refusal states stay strictly truthful.
 * - Device readiness is projected strictly from the real account/device snapshot; an
 *   unknown write outcome offers only read-only verification and never auto-resends.
 * - AI engine setup offers the four harnesses and API key vs account guidance without
 *   fake key inputs, fake auth files, or auto-writes. Configuring credentials navigates
 *   to the existing device provider-keys section when available, and missing ports or
 *   the missing built-in assistant launch warn via useNotifyUnavailable.
 */
import { useId, useState } from 'react';
import {
  Button,
  Card,
  ErrorState,
  Icon,
  LoadingState,
  Notice,
  Stepper,
} from '../../components/primitives';
import { useNotifyUnavailable } from '../../components/notifications';
import type { AccountActionResult, DeviceActionResult } from '../../features/account';
import {
  FIRST_USE_AUTH_MODES,
  FIRST_USE_HARNESSES,
  authModeLabel,
  deriveFirstUseProgress,
  harnessOptionById,
  type FirstUseAuthMode,
  type FirstUseExternalLinks,
  type FirstUseHarnessId,
} from './first-use-model';
import { PiGuideDialog } from './PiGuideDialog';
import './first-use.css';

export interface FirstUseSetupCardProps {
  readonly account: AccountActionResult;
  readonly device: DeviceActionResult;
  readonly statusLoaded: boolean;
  readonly busy: 'read' | 'login' | 'device' | 'logout' | null;
  readonly hasDeviceInit: boolean;
  readonly deviceName: string | null;
  readonly canOpenProviderKeys: boolean;
  readonly onJoinOrg?: () => void;
  readonly onInitializeDevice: () => void;
  readonly onRefreshStatus: () => void;
  readonly onOpenProviderKeys: (method: 'api-key' | 'subscription') => void;
  readonly onLaunchAssistant?: () => void;
  readonly externalLinks?: FirstUseExternalLinks;
}

export function FirstUseSetupCard({
  account,
  device,
  statusLoaded,
  busy,
  hasDeviceInit,
  deviceName,
  canOpenProviderKeys,
  onJoinOrg,
  onInitializeDevice,
  onRefreshStatus,
  onOpenProviderKeys,
  onLaunchAssistant,
  externalLinks,
}: FirstUseSetupCardProps) {
  const notifyUnavailable = useNotifyUnavailable();
  const headingId = useId();
  const [personal, setPersonal] = useState(false);
  const [harness, setHarness] = useState<FirstUseHarnessId>('codex');
  const [authMode, setAuthMode] = useState<FirstUseAuthMode>('key');
  const [inspectingDevice, setInspectingDevice] = useState(false);
  const [piGuideOpen, setPiGuideOpen] = useState(false);

  const deviceBusy = busy === 'device' || (!statusLoaded && busy === 'read');
  const progress = deriveFirstUseProgress({
    account,
    device,
    deviceBusy,
    inspectingDevice,
    invite: !!onJoinOrg && !personal,
  });

  if (!progress) {
    return null;
  }

  const selectedHarness = harnessOptionById(harness);
  const guidanceText =
    authMode === 'key' ? selectedHarness.keyGuidance : selectedHarness.accountGuidance;

  const handleOpenProviderKeys = () => {
    if (canOpenProviderKeys) {
      onOpenProviderKeys(authMode === 'key' ? 'api-key' : 'subscription');
      return;
    }
    notifyUnavailable('配置模型服务商 Key', {
      source: 'device.provider-keys',
      code: 'PORT_ABSENT',
    });
  };

  const handleLaunchAssistant = () => {
    if (onLaunchAssistant) {
      onLaunchAssistant();
      return;
    }
    notifyUnavailable('启动内置 mobe 助手', {
      source: 'first-use.assistant',
      code: 'ASSISTANT_IDENTITY_MISSING',
    });
  };

  return (
    <section className="first-use-section" aria-labelledby={headingId}>
      <Card padding="lg" className="first-use-card">
        <div className="first-use-card__head">
          <h2 id={headingId} className="first-use-card__title">首次设置</h2>
          <Stepper
            ariaLabel="首次设置进度"
            currentId={progress.currentId}
            steps={progress.steps}
          />
        </div>

        {account.status === 'unauthenticated' ? (
          <p className="first-use__hint">
            完成账号登录后，再确认当前设备状态并前往配置 AI 引擎。
          </p>
        ) : progress.currentId === 'join' ? (
          <div className="first-use__panel" data-first-use-step="join">
            <Notice tone="positive" title="当前设备已就绪" data-inline-feedback="state">
              {account.status === 'authenticated' && (account.username ?? account.owner)}
            </Notice>
            <div className="first-use__actions">
              <Button variant="primary" disabled={busy !== null} onClick={onJoinOrg}>继续加入组织</Button>
              <Button variant="text" onClick={() => setPersonal(true)}>配置个人 AI</Button>
            </div>
          </div>
        ) : progress.currentId === 'device' ? (
          <div className="first-use__panel" data-first-use-step="device">
            {deviceBusy ? (
              <LoadingState
                title="正在准备当前设备"
                description="正在读取或初始化当前设备状态，确认前不视为已就绪。"
              />
            ) : device.status === 'ready' ? (
              <>
                <Notice tone="positive" title="当前设备已就绪" data-inline-feedback="state">
                  {deviceName
                    ? `当前设备 ${deviceName} 已就绪，可以继续配置 AI 引擎。`
                    : '当前设备已就绪，可以继续配置 AI 引擎。'}
                </Notice>
                <div className="first-use__actions">
                  <Button variant="primary" onClick={() => setInspectingDevice(false)}>
                    继续配置 AI 引擎
                  </Button>
                  <Button
                    variant="text"
                    size="compact"
                    leadingIcon={<Icon name="arrow-clockwise" />}
                    disabled={busy !== null}
                    onClick={onRefreshStatus}
                  >
                    刷新设备状态
                  </Button>
                </div>
              </>
            ) : device.status === 'failed' ? (
              <ErrorState
                title="设备准备未完成"
                message={device.message}
                retryable={device.retryable !== false}
                retryLabel="重试"
                onRetry={hasDeviceInit ? onInitializeDevice : onRefreshStatus}
              />
            ) : device.status === 'unknown' ? (
              <>
                <Notice tone="warning" title="设备状态尚未确认" data-inline-feedback="state">
                  {device.message}
                </Notice>
                <div className="first-use__actions">
                  <Button
                    variant="secondary"
                    disabled={busy !== null}
                    onClick={onRefreshStatus}
                  >
                    核对设备状态
                  </Button>
                </div>
              </>
            ) : device.status === 'unavailable' ? (
              device.refusal ? (
                <div className="first-use__actions">
                  <Button
                    variant="secondary"
                    disabled={busy !== null}
                    onClick={onRefreshStatus}
                  >
                    核对设备状态
                  </Button>
                </div>
              ) : (
                <ErrorState
                  title="设备状态读取失败"
                  message={device.message ?? '暂时无法读取设备状态，请重试。'}
                  retryable
                  retryLabel="重试"
                  onRetry={onRefreshStatus}
                />
              )
            ) : (
              <>
                <Notice tone="info" title="设备准备未完成" data-inline-feedback="state">
                  {device.message ?? '账号已登录，但当前设备尚未完成初始化。'}
                </Notice>
                <div className="first-use__actions">
                  {hasDeviceInit ? (
                    <Button
                      variant="primary"
                      disabled={busy !== null}
                      onClick={onInitializeDevice}
                    >
                      准备当前设备
                    </Button>
                  ) : null}
                  <Button
                    variant="secondary"
                    disabled={busy !== null}
                    onClick={onRefreshStatus}
                  >
                    重试
                  </Button>
                </div>
              </>
            )}
          </div>
        ) : (
          <div className="first-use__panel" data-first-use-step="engine">
            <div className="first-use__panel-bar">
              <Button
                variant="text"
                size="compact"
                leadingIcon={<Icon name="arrow-left" />}
                onClick={() => onJoinOrg ? setPersonal(false) : setInspectingDevice(true)}
              >
                返回上一步
              </Button>
            </div>
            <div className="first-use__engine-head">
              <h3 className="first-use__engine-title">为 mobe 配置 AI 引擎</h3>
              <p className="first-use__hint">
                选择引擎和授权方式，再前往当前设备配置真实凭据。选择本身不会保存密钥或视为已连接。
              </p>
            </div>

            <div className="first-use__group">
              <span className="first-use__group-label">AI 引擎</span>
              <div role="radiogroup" aria-label="AI 引擎" className="first-use__choices">
                {FIRST_USE_HARNESSES.map((option) => (
                  <label key={option.id} className="first-use__choice">
                    <input
                      type="radio"
                      name="first-use-harness"
                      value={option.id}
                      checked={harness === option.id}
                      onChange={() => setHarness(option.id)}
                    />
                    <span>{option.label}</span>
                  </label>
                ))}
              </div>
            </div>

            <div className="first-use__group">
              <span className="first-use__group-label">授权方式</span>
              <div role="radiogroup" aria-label="授权方式" className="first-use__choices">
                {FIRST_USE_AUTH_MODES.map((option) => (
                  <label key={option.id} className="first-use__choice">
                    <input
                      type="radio"
                      name="first-use-auth-mode"
                      value={option.id}
                      checked={authMode === option.id}
                      onChange={() => setAuthMode(option.id)}
                    />
                    <span>{option.label}</span>
                  </label>
                ))}
              </div>
            </div>

            <div className="first-use__guidance" role="status" aria-live="polite">
              <p className="first-use__guidance-summary">
                当前选择：{selectedHarness.label} · {authModeLabel(authMode)}
              </p>
              <p className="first-use__guidance-text">{guidanceText}</p>
            </div>

            <div className="first-use__actions">
              <Button variant="primary" onClick={handleOpenProviderKeys}>
                {authMode === 'key' ? '选择供应商并添加密钥' : '选择供应商登录'}
              </Button>
              <Button variant="secondary" onClick={handleLaunchAssistant}>
                开始与 mobe 对话
              </Button>
              <Button
                variant="text"
                size="compact"
                aria-haspopup="dialog"
                onClick={() => setPiGuideOpen(true)}
              >
                我还没有这些引擎
              </Button>
            </div>
          </div>
        )}
      </Card>

      <PiGuideDialog
        open={piGuideOpen}
        onClose={() => setPiGuideOpen(false)}
        onUsePi={() => {
          setHarness('pi');
          setPiGuideOpen(false);
        }}
        {...(externalLinks ? { externalLinks } : {})}
      />
    </section>
  );
}
