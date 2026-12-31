import { useRef, useState } from 'react';
import { Button, Dialog, EmptyState, Icon } from '../../../../components/primitives';
import { useOrgDomain } from '../../../org';
import type { GrantRow, ServiceActions, ServiceModel } from './controller';

export function ServiceAction({ label, onClick, busy }: {
  label: string; onClick?: () => void; busy?: boolean;
}) {
  return <Button size="sm" disabled={!onClick || busy} onClick={onClick}>{label}{!onClick && ' · 待实现'}</Button>;
}

function expiry(row: GrantRow) {
  if (!row.effective) return '已失效';
  return row.expiresAtMs === null ? '永久' : new Date(row.expiresAtMs).toLocaleDateString() + ' 到期';
}

interface Confirmation {
  action: '撤销' | '断开';
  title: string;
  grant?: GrantRow;
  submit: () => Promise<boolean>;
}

export function ServiceRows({ received, model, actions }: {
  received: boolean; model?: ServiceModel; actions: ServiceActions;
}) {
  const { snapshot } = useOrgDomain();
  const [confirmation, confirm] = useState<Confirmation>();
  const [unknown, setUnknown] = useState(false);
  const inFlight = useRef(false);
  const [running, setRunning] = useState(false);
  const busy = running || model?.busy || model?.loading;
  const complete = model && !model.partial && !model.error && !model.loading;
  const orgName = (id: string) => snapshot.orgs?.find(org => org.id === id)?.name ?? '组织名称待确认';
  const { onConnect, onDisconnect, onReviewRevoke, onRevoke, onGuide } = actions;
  const original = confirmation?.grant;
  const changed = !!original && !model?.granted?.some(row => row.org === original.org && row.grantor === original.grantor
    && row.grantId === original.grantId && row.expiresAtMs === original.expiresAtMs && row.effective);
  const close = () => {
    if (inFlight.current) return;
    confirm(undefined);
    setUnknown(false);
  };
  async function review(row: GrantRow, title: string) {
    if (!onRevoke || busy || inFlight.current) return;
    inFlight.current = true;
    try {
      const submit = onReviewRevoke ? await onReviewRevoke(row.org, row.grantId) : () => onRevoke(row.org, row.grantId);
      if (submit) confirm({ action: '撤销', grant: row, title, submit });
    } finally {
      inFlight.current = false;
    }
  }
  async function submit() {
    if (!confirmation || inFlight.current || busy || unknown || changed) return;
    inFlight.current = true;
    setRunning(true);
    try {
      if (await confirmation.submit()) confirm(undefined);
    } catch {
      setUnknown(true);
    } finally {
      setRunning(false);
      inFlight.current = false;
    }
  }
  const buttons = (name: string | null, connected: boolean, effective: boolean, guide?: ServiceActions['onGuide'], actionable = true,
    disconnectable = actionable) => <div className="services-actions">
    {connected ? <ServiceAction label="断开" busy={busy} onClick={name && onDisconnect ? () =>
      disconnectable && confirm({ action: '断开', title: name, submit: () => onDisconnect(name) }) : undefined} />
      : <ServiceAction label="连接" busy={busy} onClick={name && onConnect && actionable ? () => onConnect(name) : undefined} />}
    {effective && <ServiceAction label="使用说明" busy={busy} onClick={name && guide && actionable ? () => guide(name) : undefined} />}
  </div>;
  const mappings = model?.mappings?.filter(row => model.grantsUnavailable
    || !model.received?.some(grant => grant.serviceName === row.name));
  return <>
    <section>
      <h2>{received ? '共享给我的服务' : '我发出的授权'}</h2>
      {!model && <div className="services-row">
        <Icon name={received ? 'plugs-connected' : 'users'} size="lg" />
        {received ? <>
          <div><strong>收到的授权与本机连接</strong>
            <p role="note">服务列表与映射状态待实现。连接模型网关无需导入对方密钥。</p></div>
          <div className="services-actions">{['连接', '断开', '使用说明'].map(label =>
            <ServiceAction key={label} label={label} />)}</div>
        </> : <>
          <p role="note">授权列表与到期时间待实现</p>
          <ServiceAction label="撤销" />
        </>}
      </div>}
      {received ? <>
        {complete && model.received?.length === 0 && <EmptyState title="还没有收到共享" />}
        {model?.received?.map(row => <div className="services-row" key={row.org + '/' + row.grantor + '/' + row.grantId}>
          <Icon name="plugs-connected" size="lg" />
          <div><strong>{row.serviceName ?? row.service?.name ?? '服务名待确认'}</strong>
            <p>{orgName(row.org)} · 来自 {row.grantor} · {expiry(row)}</p>
            <p>{row.connected ? '已连接' : '未连接'}{row.service?.kind === 'model-gateway' && ' · 模型网关'}</p>
          </div>
          {(row.effective || row.connected) && <>
            {buttons(row.serviceName, row.connected, row.effective, onGuide,
              !row.actionReason && !model?.grantsUnavailable, true)}
            {(row.actionReason || model?.grantsUnavailable) && <p role="note">{row.actionReason ?? '授权状态未确认，不能连接或查看说明。'}</p>}
          </>}
        </div>)}
      </> : <>
        {complete && model.granted?.length === 0 && <EmptyState title="还没有发出授权" />}
        {model?.granted?.map(row => {
          const target = row.recipient === '@members' ? '整个组织' : row.recipient
            ? row.recipient.owner + ' · ' + row.recipient.deviceId : '接收方待确认';
          const name = row.service?.name ?? (row.service ? '端口 ' + row.service.port : '服务待确认');
          return <div className="services-row" key={row.org + '/' + row.grantId}>
            <Icon name="users" size="lg" />
            <div><strong>{name} → {target}</strong><p>{orgName(row.org)} · {expiry(row)}</p></div>
            {row.effective && <ServiceAction label="撤销" busy={busy} onClick={onRevoke ? () =>
              void review(row, `${orgName(row.org)} · ${name} → ${target}`) : undefined} />}
          </div>;
        })}
      </>}
    </section>
    {received && mappings && mappings.length > 0 && <section>
      <h2>其他本机映射</h2>
      {mappings.map(row => <div key={row.name} className="services-row">
        <Icon name="plugs-connected" size="lg" />
        <div><strong>{row.name}</strong><p>{row.state === 'listening' && row.localPort
          ? `本机端口 ${row.localPort} · 正在监听` : row.errorCode ?? '映射状态待确认'}</p>
          {model?.grantsUnavailable && <p role="note">授权列表未完整核实，不能查看说明。</p>}</div>
        {buttons(row.name, true, true, model?.grantsUnavailable || model?.receivedNames?.has(row.name) ? undefined : onGuide)}
      </div>)}
    </section>}
    {confirmation && <Dialog open title={confirmation.action + '服务' + (confirmation.action === '撤销' ? '授权' : '')}
      onClose={close} closeOnBackdrop actions={[
        { label: '取消', disabled: running, onClick: close },
        { label: '确认' + confirmation.action, variant: 'danger', onClick: submit, disabled: busy || unknown || changed, loading: running },
      ]}>
      <strong>{confirmation.title}</strong>
      {changed && <p role="alert">原授权已失效或变更，请取消后刷新核对。</p>}
      <p>{confirmation.action === '撤销' ? '只撤销这份授权，其他授权仍有效。' : '停止本机映射，保留原有授权。'}</p>
      {unknown ? <p role="alert">结果未确认，请刷新核对。</p> : model?.error && <p role="alert">{model.error}</p>}
    </Dialog>}
  </>;
}
