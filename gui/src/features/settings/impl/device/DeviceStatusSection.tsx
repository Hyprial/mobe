/**
 * One shared initialization gate; device data is mounted only for an initialized account.
 * A status read refused before dispatch hides only the account/initialization block; the
 * cards that have ports still render (the shell hides the page when none exist).
 *
 * Decision record (GUI rework F, critic-486 M6, 2026-12-09): the formal composition no longer supplies the
 * device initialization action (P4-R5; P4 brings it back as its own port). Until then a signed-in device that is
 * not ready and whose status carries no message is not shown as if all were well: it gets one status that says
 * the device is not initialised yet. The card offers no control, because there is none to offer; a button that
 * could do nothing would be a fake one.
 */
import type { ReactNode } from 'react';
import { useState } from 'react';
import { Button, Card, Notice } from '../../../../components/primitives';
import { useAccountSettings, type AccountActions } from '../../../account';
import type { LocalManagementApi } from '../api';
import { LocalManagementSection } from '../LocalManagementSection';
import { RefreshButton } from '../views/Readout';

export function DeviceStatusSection({ actions, api, children }: {
  readonly actions: AccountActions; readonly api?: LocalManagementApi; readonly children?: ReactNode;
}) {
  const { snapshot, busy, run, hasDeviceInit } = useAccountSettings(actions);
  const [loginRequired, setLoginRequired] = useState(false);
  if (snapshot.account.status === 'unauthenticated') return !hasDeviceInit ? null : <Card as="section" padding="lg" className="settings-card" aria-label="初始化当前设备">
    <Button variant="primary" onClick={() => setLoginRequired(true)}>初始化当前设备</Button>
    {loginRequired && <p role="status">请先登录</p>}
  </Card>;
  const cards = <>{api && <LocalManagementSection api={api} />}{children}</>;
  if (snapshot.account.status === 'unavailable' && snapshot.account.refusal) return cards;
  if (snapshot.account.status !== 'authenticated') return <p role="status">{busy === 'read' ? '正在读取…' : '账号状态未确认'}</p>;
  if (snapshot.device.status === 'ready') return cards;
  if (!hasDeviceInit) {
    if (snapshot.device.message) {
      return <Card as="section" padding="lg" className="settings-card" aria-label="设备状态">
        <Notice tone="warning" title="设备状态待恢复">{snapshot.device.message}</Notice>
        <RefreshButton label="刷新设备状态" disabled={busy !== null} onClick={() => void run('read', '刷新设备状态')} />
      </Card>;
    }
    if (snapshot.device.status === 'not-ready') {
      return <Card as="section" padding="lg" className="settings-card" aria-label="设备状态">
        <Notice tone="warning" title="设备状态">设备尚未初始化</Notice>
      </Card>;
    }
    return cards;
  }
  const device = snapshot.device;
  const unsettled = ['unknown', 'unavailable', 'failed'].includes(device.status);
  return <Card as="section" padding="lg" className="settings-card" aria-label="初始化当前设备">
    <Button variant="primary" disabled={busy !== null || device.status === 'unknown'} onClick={() => void run('device')}>
      {busy === 'device' ? '正在初始化…' : '初始化当前设备'}
    </Button>
    {unsettled && <>
      <Notice tone="warning" title={device.status === 'unknown' ? '初始化状态未确认' : '初始化未完成'}>{device.message}</Notice>
      <RefreshButton label="初始化状态" disabled={busy !== null} onClick={() => void run('read', '刷新初始化状态')} />
    </>}
  </Card>;
}
