/**
 * Decision record (first-use onboarding, #522 F01-F04 B01-B03, 2026-12-12):
 * - Device and AI settings open independently from the user settings list.
 * - Device readiness is projected strictly from the real account/device snapshot; an
 *   unknown write outcome offers only read-only verification and never auto-resends.
 * - AI engine setup offers the four harnesses and API key vs account guidance without
 *   fake key inputs, fake auth files, or auto-writes. Configuring credentials navigates
 *   to the existing device provider-keys section when available, and missing ports or
 *   the missing built-in assistant launch warn via useNotifyUnavailable.
 */
import { useState } from 'react';
import {
  Button,
  Card,
  ErrorState,
  Icon,
  LoadingState,
  Notice,
} from '../../components/primitives';
import { useNotifyUnavailable } from '../../components/notifications';
import type { DeviceActionResult } from '../../features/account';
import {
  FIRST_USE_AUTH_MODES,
  FIRST_USE_HARNESSES,
  authModeLabel,
  harnessOptionById,
  type FirstUseAuthMode,
  type FirstUseExternalLinks,
  type FirstUseHarnessId,
} from './first-use-model';
import { PiGuideDialog } from './PiGuideDialog';
import './first-use.css';

export interface FirstUseSetupCardProps {
  readonly section: 'ai' | 'device-status';
  readonly device: DeviceActionResult;
  readonly statusLoaded: boolean;
  readonly busy: 'read' | 'login' | 'device' | 'logout' | null;
  readonly hasDeviceInit: boolean;
  readonly deviceName: string | null;
  readonly canOpenProviderKeys: boolean;
  readonly onInitializeDevice: () => void;
  readonly onRefreshStatus: () => void;
  readonly onOpenProviderKeys: (method: 'api-key' | 'subscription') => void;
  readonly onLaunchAssistant?: () => void;
  readonly externalLinks?: FirstUseExternalLinks;
}

export function FirstUseSetupCard({
  section,
  device,
  statusLoaded,
  busy,
  hasDeviceInit,
  deviceName,
  canOpenProviderKeys,
  onInitializeDevice,
  onRefreshStatus,
  onOpenProviderKeys,
  onLaunchAssistant,
  externalLinks,
}: FirstUseSetupCardProps) {
  const notifyUnavailable = useNotifyUnavailable();
  const [harness, setHarness] = useState<FirstUseHarnessId>('codex');
  const [authMode, setAuthMode] = useState<FirstUseAuthMode>('key');
  const [piGuideOpen, setPiGuideOpen] = useState(false);

  const deviceBusy = busy === 'device' || (!statusLoaded && busy === 'read');
  const showDevice = section === 'device-status' || deviceBusy || device.status !== 'ready';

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
    <div className="first-use-section">
      <Card padding="lg" className="first-use-card">
        {showDevice ? (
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
                    ? `当前设备 ${deviceName} 已就绪。`
                    : '设备状态已确认。'}
                </Notice>
                <div className="first-use__actions">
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
            <div className="first-use__engine-head">
              <h2 className="first-use__engine-title">为 mobe 配置 AI 引擎</h2>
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
    </div>
  );
}
