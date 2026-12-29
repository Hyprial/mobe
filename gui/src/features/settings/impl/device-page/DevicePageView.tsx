/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.5, §2.1a; ppx-v2, 2026-12-12):
 * - Content only: the route wraps it in ShellPage with `model.title`, as it does for the four section views.
 * - Sections the device cannot be managed from here are plain rows reading 「到该设备上管理」, not links.
 * - The agent list is drawn only from agent.list; when that read fails the page says so instead of inventing
 *   names. Remote devices show only the count from the device list.
 * - 「重启 daemon」 appears only when the actions carry onAskRestart, and always goes through a confirmation.
 * - The shared daemon proxy dialog opens only from the current device page (never on remote devices).
 * - 连接手机 (#1478) opens the phone pairing dialog, also only on the current device and only when the
 *   mobile.pair methods are admitted (the `mobilePairing` port exists).
 */
import { useState, type ReactNode } from 'react';
import { Button, ConfirmDialog, EmptyState, ErrorState, Icon, ListRow, LoadingState, Notice } from '../../../../components/primitives';
import type { DaemonProxyApi } from '../api/daemon-proxy-api';
import type { MobilePairingApi } from '../api/mobile-pairing-api';
import { DaemonProxyDialog } from '../daemon-proxy/DaemonProxyDialog';
import { MobilePairingDialog } from '../mobile-pairing/MobilePairingDialog';
import type { DevicePageActions, DevicePageViewModel } from './device-page-view-model';

export interface DevicePageViewProps {
  readonly onRestartDeclined?: () => void;
  readonly onRemove?: () => void;
  readonly daemonProxy?: DaemonProxyApi;
  readonly mobilePairing?: MobilePairingApi;
  readonly pairingIdentity?: ReactNode;
  readonly model: DevicePageViewModel;
  readonly actions: DevicePageActions;
}

function StatusBlock({ model, actions }: DevicePageViewProps) {
  const daemon = model.daemon;
  return (
    <section className="device-block" aria-label="状态">
      <div className="device-block__header">
        <h2>状态</h2>
        {model.scope === 'current' ? <Button variant="text" size="compact" onClick={actions.onRefresh}>刷新</Button> : null}
      </div>
      <dl className="device-facts">
        {daemon ? (
          <div>
            <dt>daemon</dt>
            <dd>{daemon.kind === 'loading' ? '正在读取…' : daemon.kind === 'ready' ? daemon.label : '状态未确认'}</dd>
          </div>
        ) : null}
        {model.presenceText ? (
          <div>
            <dt>在线状态</dt>
            <dd>{model.presenceText}</dd>
          </div>
        ) : null}
        {model.facts.map((fact) => (
          <div key={fact.label}>
            <dt>{fact.label}</dt>
            <dd>{fact.value}</dd>
          </div>
        ))}
      </dl>
      {daemon && daemon.kind !== 'loading' && daemon.kind !== 'ready' ? (
        <Notice tone="warning" role="status">{daemon.message}</Notice>
      ) : null}
    </section>
  );
}

function AgentsBlock({ model, actions }: DevicePageViewProps) {
  const agents = model.agents;
  if (!agents) return null;
  return (
    <section className="device-block" aria-label="Agent">
      <div className="device-block__header">
        <h2>Agent</h2>
      </div>
      {agents.kind === 'loading' ? <p role="status">正在读取 Agent…</p> : null}
      {agents.kind === 'failed' ? <p>Agent 列表读取失败，可点「刷新」重试。</p> : null}
      {agents.kind === 'count' ? <p>{`${agents.count} 个 Agent`}</p> : null}
      {agents.kind === 'list' && agents.rows.length === 0 ? <p>这台设备上还没有 Agent。</p> : null}
      {agents.kind === 'list' && agents.rows.length > 0 ? (
        <ul className="device-list" aria-label="Agent 列表">
          {agents.rows.map((agent) => (
            <li key={agent.agentId}>
              <ListRow
                title={agent.name}
                subtitle={agent.running ? '运行中' : '未运行'}
                onClick={() => actions.onOpenAgent(agent.agentId)}
              />
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}

function SectionsBlock({ model, actions }: DevicePageViewProps) {
  if (model.sections.length === 0) return null;
  return (
    <section className="device-block" aria-label="管理">
      <ul className="device-list">
        {model.sections.map((section) => (
          <li key={section.id}>
            {section.manageHere ? (
              <ListRow title={section.label} onClick={() => actions.onOpenSection(section.id)} />
            ) : (
              <ListRow title={section.label} subtitle="到该设备上管理" className="device-row--remote" />
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function DevicePageView({ model, actions, onRestartDeclined, onRemove, daemonProxy, mobilePairing, pairingIdentity }: DevicePageViewProps) {
  const [proxyOpen, setProxyOpen] = useState(false);
  const [phonesOpen, setPhonesOpen] = useState(false);

  if (model.status === 'loading') return <LoadingState title="正在读取设备" />;
  if (model.status === 'error') {
    return <ErrorState title="设备信息读取失败" message="这次没有拿到设备列表，请重试。" retryable retryLabel="重试" onRetry={actions.onRetryDevices} />;
  }
  if (model.status === 'not-found') {
    return (
      <EmptyState
        title="找不到这台设备"
        description="设备列表里没有它。"
        action={{ label: '返回设备列表', onClick: actions.onBackToDevices }}
      />
    );
  }
  const restart = model.restart;
  return (
    <div className="device-page">
      {model.offlineBanner ? <Notice tone="warning" role="status">{model.offlineBanner}</Notice> : null}
      <StatusBlock model={model} actions={actions} />
      <AgentsBlock model={model} actions={actions} />
      <SectionsBlock model={model} actions={actions} />
      {model.scope === 'current' ? (
        <>
          <section className="device-block" aria-label="网络">
            <ul className="device-list">
              <li>
                <ListRow
                  title="网络代理"
                  subtitle="管理本机 daemon 代理"
                  trailing={<Icon name="caret-right" size="sm" />}
                  onClick={() => setProxyOpen(true)}
                />
              </li>
            </ul>
          </section>
          <DaemonProxyDialog open={proxyOpen} onClose={() => setProxyOpen(false)} api={daemonProxy} />
        </>
      ) : null}
      {model.scope === 'current' && mobilePairing ? (
        <>
          <section className="device-block" aria-label="手机">
            <ul className="device-list">
              <li>
                <ListRow
                  title="连接手机"
                  subtitle="配对手机，查看或撤销已配对的手机"
                  trailing={<Icon name="caret-right" size="sm" />}
                  onClick={() => setPhonesOpen(true)}
                />
              </li>
            </ul>
          </section>
          <MobilePairingDialog identity={pairingIdentity} open={phonesOpen} onClose={() => setPhonesOpen(false)} api={mobilePairing} />
        </>
      ) : null}
      {model.scope === 'current' && (onRemove || onRestartDeclined) && (
        <div className="device-page__actions">
          {!restart && onRestartDeclined && <Button onClick={onRestartDeclined}>重启 daemon</Button>}
          {onRemove && <Button variant="danger" onClick={onRemove}>移除设备</Button>}
        </div>
      )}
      {restart && actions.onAskRestart && actions.onConfirmRestart ? (
        <>
          <div className="device-page__actions">
            <Button variant="secondary" onClick={actions.onAskRestart} disabled={restart.busy}>重启 daemon</Button>
          </div>
          <ConfirmDialog
            open={restart.confirming}
            title="重启 daemon"
            body="daemon 会先停止再启动，界面会在它回来后重新连接。"
            confirmLabel="重启"
            cancelLabel="取消"
            busy={restart.busy}
            onConfirm={actions.onConfirmRestart}
            onCancel={actions.onCancelRestart}
          />
        </>
      ) : null}
    </div>
  );
}
