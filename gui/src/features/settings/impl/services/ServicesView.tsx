import { useRef, useState } from 'react';
import { Button, Dialog, Field, Icon, Select, Tabs } from '../../../../components/primitives';
import { ShellPage } from '../../../../components/shell';
import { CheckedProviderAccounts, type ProviderAccountsApi, type ProviderKeysViewProps } from '../../../model';
import { useOrgDomain, useViewedOrgDetail } from '../../../org';
import './services.css';

import type { ServiceModel, ServicesController, ShareSelection } from './controller';
import { ServiceAction, ServiceRows } from './ServiceRows';

interface ServicesProps extends ServicesController {
  currentOrgId: string | null;
  providers?: ProviderAccountsApi;
  onBack?: () => void;
}

export function canOpenServices(canCall: (method: string) => boolean): boolean {
  return canCall('user.provider.list') || canCall('org.list') || canCall('service.grants') || canCall('network.exposures');
}

function GatewaySummary({ model, actions }: ProviderKeysViewProps) {
  if (model.gateway === 'loading') return <p role="status">正在读取本机模型账号…</p>;
  if (model.recovery) return <>
    {model.gateway === 'running' && <p>本机 Magpie · 已配置 {model.providers.length} 个服务商的本机模型账号</p>}
    <p role="alert">{model.recovery.title}。{model.recovery.hint}
      <Button size="compact" variant="text" onClick={actions.onRefresh}>{model.recovery.retry}</Button></p>
  </>;
  if (model.gateway !== 'running') return <p role="status">本机模型账号状态未确认。
    <Button size="compact" variant="text" onClick={actions.onRefresh}>重新读取</Button></p>;
  return <p>本机 Magpie · 已配置 {model.providers.length} 个服务商的本机模型账号</p>;
}

const DURATIONS = [['3', '3 天'], ['7', '7 天'], ['30', '30 天'], ['permanent', '永久']] as const;

function ShareDialog({ currentOrgId, close, onShare, port, model }: {
  currentOrgId: string | null; close: () => void; port?: number; model?: ServiceModel;
  onShare?: (selection: ShareSelection) => Promise<boolean>;
}) {
  const { snapshot } = useOrgDomain();
  const inFlight = useRef(false);
  const [busy, setBusy] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const { viewedId, detailError, retry } = useViewedOrgDetail({ currentOrgId }, undefined, 'members');
  const org = snapshot.orgs?.find(row => row.id === viewedId);
  const detail = org && snapshot.details[org.id];
  const [pinnedOrg] = useState(viewedId);
  const [whole, setWhole] = useState(false);
  const [device, setDevice] = useState('');
  const [expiry, setExpiry] = useState<string>('7');
  const devices = detail?.people?.flatMap(member => member.machineIds.flatMap(id => {
    const machine = detail.machines?.find(row => row.id === id && !row.current && row.ownerLabel.replace(/^user:/, '') === member.account);
    return machine ? [{ value: `${member.account}/${id}`, label: `${member.displayName} · ${machine.hostname}` }] : [];
  }));
  const unknown = (pinnedOrg !== null && pinnedOrg !== viewedId) || snapshot.status === 'error' || detailError || snapshot.status === 'unwired';
  const recipient = whole ? '@members' : devices?.find(row => row.value === device)?.value;
  const ready = org?.lifecycle === 'active' && !org.namePending && snapshot.status === 'ready' && !unknown && recipient;
  async function submit() {
    if (!ready || !org || !recipient || !onShare || inFlight.current || uncertain || model?.busy) return;
    inFlight.current = true;
    setBusy(true);
    const expiresAtMs = expiry === 'permanent' ? null : Date.now() + Number(expiry) * 86_400_000;
    try {
      if (await onShare({ org: org.id, device: recipient, expiresAtMs })) close();
    } catch {
      setUncertain(true);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }
  return <Dialog open onClose={() => { if (!inFlight.current) close(); }} closeOnBackdrop title="共享给组织" className="services-share"
    description={port ? `允许获授权的设备访问本机端口 ${port}。` : '获授权的设备通过本机 Magpie 网关使用模型。密钥留在本机，用量计入提供方。'}
    actions={[{ label: '取消', disabled: busy, onClick: close }, {
      label: onShare ? '确认共享' : model ? '等待服务就绪' : '确认共享 · 待实现', variant: 'primary',
      disabled: !ready || !onShare || busy || uncertain || model?.busy || model?.loading, onClick: submit,
    }]}>
    <div className="services-form">
      <strong>当前组织 · {org?.name ?? (unknown ? '未确认' : snapshot.status === 'ready' ? '请先加入组织' : '读取中…')}</strong>
      {pinnedOrg && pinnedOrg !== viewedId && <p role="alert">组织已变化，请关闭后重新选择。</p>}
      {unknown && <Button size="sm" onClick={retry}>重新读取组织</Button>}
      <fieldset disabled={busy} aria-describedby="service-scope-note">
        <legend>共享范围</legend>
        <label><input type="radio" name="scope" checked={!whole} onChange={() => setWhole(false)} />某个成员的一台设备</label>
        <label><input type="radio" name="scope" checked={whole} onChange={() => setWhole(true)} />整个组织的所有设备</label>
      </fieldset>
      <p id="service-scope-note">{whole ? '包含所有成员现在和以后加入组织的设备，换设备不用重新授权。'
        : '授权只对所选的这一台设备有效。对方换设备或使用另一台设备时，需要重新授权。'}</p>
      {!whole &&
        <Field label="选择设备" htmlFor="service-device">
          <Select id="service-device" value={devices?.some(row => row.value === device) ? device : ''}
            disabled={busy || !devices?.length || Boolean(unknown)} onValueChange={setDevice}
            options={[{ value: '', label: !devices || unknown ? '设备名册未确认' : devices.length ? '选择成员的一台设备' : '没有其他成员设备' }, ...devices ?? []]} />
        </Field>}
      <fieldset disabled={busy}>
        <legend>有效期</legend>
        {DURATIONS.map(([id, label]) => <label key={id}>
          <input type="radio" name="expiry" checked={expiry === id} onChange={() => setExpiry(id)} />{label}
        </label>)}
      </fieldset>
      {!model && <p role="note">待实现 · 当前只能查看共享选项，不会开放端口或写入授权。</p>}
      {uncertain ? <p role="alert">结果未确认，请刷新核对。</p> : model?.error && <p role="alert">{model.error}</p>}
      {model?.notice && <p role="status">{model.notice}</p>}
    </div>
  </Dialog>;
}

export function ServicesView({ currentOrgId, providers, onBack, model, actions = {} }: ServicesProps) {
  const [tab, setTab] = useState<'local' | 'received'>('local');
  const [sharing, setSharing] = useState<'gateway' | number>();
  const busy = model?.busy || model?.loading;
  const gateway = model?.gateway;
  const port = typeof sharing === 'number' ? sharing : undefined;
  const sharePort = actions.onSharePort;
  const submit = port !== undefined ? (sharePort && model?.exposures?.some(row => row.port === port && !row.kind)
    ? (selection: ShareSelection) => sharePort(port, selection) : undefined)
    : gateway?.ready ? actions.onShareGateway : undefined;
  return <ShellPage title="服务" className="services-page" onBack={onBack} backLabel={onBack ? '返回本机模型账号' : undefined}
    actions={actions.onRefresh && <Button size="sm" onClick={actions.onRefresh} disabled={busy}>刷新</Button>}>
    <div className="services-body" aria-busy={busy}>
      <Tabs label="服务方向" value={tab} onChange={setTab}
        items={[{ id: 'local', label: '本机服务' }, { id: 'received', label: '共享给我' }]} />
      {model?.loading && <p role="status">正在读取服务…</p>}
      {model?.error && <p role="alert">{model.error}</p>}
      {model?.partial && <p role="status">部分记录未能读取，当前列表不完整。</p>}
      {model?.notice && <p role="status">{model.notice}</p>}
      {tab === 'local' && <section>
        <h2>本机可共享的服务</h2>
        <div className="services-row services-gateway">
          <Icon name="sparkle" size="lg" />
          <div><strong>模型网关 (model-gateway)</strong>
            {providers && <CheckedProviderAccounts api={providers}
              intent={<p>允许后显示本机账号的服务商数量。共享网关需另行确认。</p>}>
              {controller => <GatewaySummary {...controller} />}
            </CheckedProviderAccounts>}
            <p>{!gateway ? '网关端口待确认' : !gateway.ready ? '网关尚未就绪' : gateway.exposurePort
              ? `已开放端口 ${gateway.exposurePort}` : '共享前需开放本机网关'}。密钥留在本机。</p>
          </div>
          <Button variant="primary" size="sm" aria-haspopup="dialog" disabled={busy}
            onClick={() => setSharing('gateway')}>共享给组织</Button>
        </div>
        {!model && <div className="services-row">
          <Icon name="hard-drives" size="lg" />
          <div><strong>普通服务</strong><p>已开放端口列表待实现</p></div>
          <ServiceAction label="共享" />
        </div>}
        {model?.exposures?.filter(row => !row.kind).map(row => <div className="services-row" key={row.port}>
          <Icon name="hard-drives" size="lg" />
          <div><strong>普通服务</strong><p>已开放端口 {row.port}</p></div>
          <ServiceAction label="共享给组织" busy={busy} onClick={sharePort ? () => setSharing(row.port) : undefined} />
        </div>)}
      </section>}
      <ServiceRows key={currentOrgId} received={tab === 'received'} model={model} actions={actions} />
    </div>
    {sharing !== undefined && <ShareDialog key={currentOrgId} currentOrgId={currentOrgId} port={port} model={model}
      onShare={submit} close={() => setSharing(undefined)} />}
  </ShellPage>;
}
