import { useRef, useState } from 'react';
import { Button, Notice, Select } from '../../../../components/primitives';
import { useOrgDomain } from '../domain/context';
import type { AuthorityChange, OrgSummary } from '../domain/types';

const syncLabels = {
  ready: '已同步',
  pending: '等待同步或续租',
  'waiting-for-sync': '已授权，等待组织同步',
  unknown: '状态未知',
};

export function AuthorityControls({ org }: { readonly org: OrgSummary }) {
  const { gateway, guard, snapshot } = useOrgDomain();
  const [target, setTarget] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const inFlight = useRef(false);
  const state = org.authority;
  if (!state) return <p className="org-manage__hint">授权设备状态未知</p>;
  const automatic = state.policy === 'same-account-auto';
  const edit = org.role === 'owner' && !org.parentId && state.syncState === 'ready' && gateway.configureAuthorities;
  const machines = snapshot.details[org.id]?.machines;
  function name(id: string) {
    const device = machines?.find((machine) => machine.id === id);
    return device?.current ? `本机（${id}）` : id;
  }
  const candidates = state.eligibleDevices.filter((id) => !state.authorities.includes(id));
  const selected = candidates.includes(target) ? target : '';
  async function change(patch: AuthorityChange) {
    if (!edit || inFlight.current || !guard('管理授权设备', 'configureAuthorities')) return;
    inFlight.current = true;
    setBusy(true);
    setMessage('');
    try {
      const result = await edit(org.id, patch);
      if (result.kind === 'ok') setTarget('');
      else if (result.kind === 'failed') setMessage(result.message);
      else setMessage('暂时无法确认授权设置，请刷新后核对。');
    } catch {
      setMessage('授权结果未确认，请刷新组织后核对。');
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }
  return (
    <section className="org-manage__panel" aria-label="设备授权">
      <dl className="org-manage__facts">
        <div><dt>授权方式</dt><dd>{automatic ? '同账号设备自动授权' : '由所有者手动授权'}</dd></div>
        <div><dt>本机状态</dt><dd>
          {state.localRole === 'authority' ? '授权方' : state.localRole === 'member' ? '普通成员' : '角色未知'}
          {' · '}{syncLabels[state.syncState]}
          {state.leaseRemainingSeconds !== null ? ` · 租约剩余 ${state.leaseRemainingSeconds} 秒` : ''}
        </dd></div>
        <div><dt>授权设备</dt><dd>
          <ul className="org-manage__devices">
            {state.authorities.map((id) => (
              <li key={id}>
                <span>{name(id)}</span>
                {edit && (selected || state.authorities.length > 1) ? (
                  <Button variant="secondary" size="sm" disabled={busy}
                    aria-label={selected ? `从 ${id} 转移到 ${selected}` : `撤销 ${id} 的授权`}
                    onClick={() => void change(selected ? { add: selected, remove: id } : { remove: id })}>
                    {selected ? '转移给所选设备' : '撤销授权'}
                  </Button>
                ) : null}
              </li>
            ))}
          </ul>
        </dd></div>
      </dl>
      {edit ? (
        <div className="org-manage__actions">
          <Button variant="secondary" size="sm" disabled={busy}
            onClick={() => void change({ policy: automatic ? 'owner-grant' : 'same-account-auto' })}>
            {automatic ? '改为手动授权' : '允许同账号设备自动授权'}
          </Button>
          {candidates.length ? (
            <>
              <Select aria-label="选择授权设备" value={selected} onValueChange={setTarget} disabled={busy}
                options={[{ value: '', label: '选择设备' }, ...candidates.map((value) => ({ value, label: name(value) }))]} />
              <Button variant="secondary" size="sm" disabled={busy || !selected}
                onClick={() => void change({ add: selected })}>添加授权</Button>
            </>
          ) : null}
        </div>
      ) : null}
      {message ? <Notice tone="danger" role="alert">{message}</Notice> : null}
    </section>
  );
}
