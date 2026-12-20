/**
 * Decision record (first-use onboarding, #522 F01-F04 B01-B03, 2026-12-12):
 * - Cohesive first-use progress, real device readiness check, and AI engine guidance
 *   composed on the settings landing list. Unconfirmed accounts render nothing here so
 *   error and refusal states stay strictly truthful.
 * - Device readiness is projected strictly from the real account/device snapshot; an
 *   unknown write outcome offers only read-only verification and never auto-resends.
 * - Device tools and credential actions open on demand. Older clients keep the provider page link.
 * - Update (本机模型账号, journey M1–M3, #1521, 2026-12-20): the third step is 本机模型账号. It no longer
 *   asks for a harness or an auth mode and no longer says it configures mobe: adding an account only gives
 *   this device a model account that every Agent here shares. With the provider port the card opens the shared
 *   `LocalModelAccounts` surface inline (provider first, then 账号登录 or API Key); without it the button
 *   opens the device's account page. The harness choice for mobe belongs to the conversation page.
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
import { deriveFirstUseProgress } from './first-use-model';
import { DeviceTools, LocalModelAccounts, type ProviderAccountsApi } from '../../features/model';
import './first-use.css';

export interface FirstUseSetupCardProps {
  readonly account: AccountActionResult;
  readonly device: DeviceActionResult;
  readonly statusLoaded: boolean;
  readonly busy: 'read' | 'login' | 'device' | 'logout' | null;
  readonly hasDeviceInit: boolean;
  readonly deviceName: string | null;
  readonly canOpenProviderKeys: boolean;
  readonly providerApi?: ProviderAccountsApi;
  readonly onInitializeDevice: () => void;
  readonly onRefreshStatus: () => void;
  readonly onOpenProviderKeys: () => void;
  readonly onLaunchAssistant?: () => void;
}

export function FirstUseSetupCard({
  account,
  device,
  statusLoaded,
  busy,
  hasDeviceInit,
  deviceName,
  canOpenProviderKeys,
  providerApi,
  onInitializeDevice,
  onRefreshStatus,
  onOpenProviderKeys,
  onLaunchAssistant,
}: FirstUseSetupCardProps) {
  const notifyUnavailable = useNotifyUnavailable();
  const headingId = useId();
  const [inspectingDevice, setInspectingDevice] = useState(false);
  const [panel, setPanel] = useState<'accounts' | 'tools' | null>(null);

  const deviceBusy = busy === 'device' || (!statusLoaded && busy === 'read');
  const progress = deriveFirstUseProgress({
    account,
    device,
    deviceBusy,
    inspectingDevice,
  });

  if (!progress) {
    return null;
  }

  const handleOpenProviderKeys = () => {
    if (canOpenProviderKeys) {
      onOpenProviderKeys();
      return;
    }
    notifyUnavailable('添加本机模型账号', {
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
            完成账号登录后，再确认当前设备状态并添加本机模型账号。
          </p>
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
                    ? `当前设备 ${deviceName} 已就绪，可以继续添加本机模型账号。`
                    : '当前设备已就绪，可以继续添加本机模型账号。'}
                </Notice>
                <div className="first-use__actions">
                  <Button variant="primary" onClick={() => setInspectingDevice(false)}>
                    继续添加本机模型账号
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
          <div className="first-use__panel" data-first-use-step="accounts">
            <div className="first-use__panel-bar">
              <Button
                variant="text"
                size="compact"
                leadingIcon={<Icon name="arrow-left" />}
                onClick={() => setInspectingDevice(true)}
              >
                返回上一步
              </Button>
            </div>
            <div className="first-use__engine-head">
              <h3 className="first-use__engine-title">本机模型账号</h3>
              <p className="first-use__hint">
                账号和 Key 属于这台设备，本机所有 Agent 共用；添加后在 Agent 的「运行」里选模型。可跳过此步，直接加入组织、群聊或 @ 群内已有 Agent。
              </p>
            </div>

            <div className="first-use__actions">
              <Button
                variant="primary"
                {...(providerApi ? { 'aria-expanded': panel === 'accounts' } : {})}
                onClick={providerApi ? () => setPanel(panel === 'accounts' ? null : 'accounts') : handleOpenProviderKeys}
              >
                添加本机模型账号
              </Button>
              {providerApi && <Button aria-expanded={panel === 'tools'} onClick={() => setPanel(panel === 'tools' ? null : 'tools')}>第三方依赖</Button>}
              {(!providerApi || onLaunchAssistant) && <Button variant="secondary" onClick={handleLaunchAssistant}>
                开始与 mobe 对话
              </Button>}
            </div>
            {providerApi && panel === 'accounts' && <LocalModelAccounts api={providerApi} />}
            {providerApi && panel === 'tools' && <DeviceTools api={providerApi} />}
          </div>
        )}
      </Card>
    </section>
  );
}
