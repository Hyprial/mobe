import { useLayoutEffect, useRef, useState } from 'react';
import { Button } from '../../../../components/primitives';
import type { Review } from './Admission';

type Setting = NonNullable<Awaited<ReturnType<Review['send']>>['reception']>;
type Choice = { address: string; name: string; host: string };
export type ReceptionAccess = {
  send: Review['send'];
  org?: { id: string; name: string };
  label: (org: string) => string;
  choices: readonly Choice[];
  scope: string;
};

type Change = { recipient: string; org: string } | null;
type State =
  | { stage: 'closed' | 'reading' | 'saving' | 'unknown' | 'changed' | 'failed' }
  | { stage: 'ready'; current: Setting; selection?: Change };

function valid(setting: Setting | undefined): setting is Setting {
  return typeof setting?.version === 'string' && setting.version.length > 0
    && ((setting.org === null && setting.recipient === null)
      || (typeof setting.org === 'string' && setting.org.length > 0
        && typeof setting.recipient === 'string' && setting.recipient.startsWith('agent:')));
}

export function ReceptionSettings({ root, access }: { root: string; access: ReceptionAccess }) {
  const [state, setState] = useState<State>({ stage: 'closed' });
  const generation = useRef(0);
  const busy = useRef(false);
  const { org, choices, send } = access;
  useLayoutEffect(() => {
    const value = ++generation.current;
    busy.current = false;
    setState({ stage: 'closed' });
    return () => { if (value === generation.current) ++generation.current; };
  }, [send, root, access.scope]);

  async function run(update?: { from: Setting; to: Change }) {
    if (busy.current) return;
    const mine = generation.current;
    busy.current = true;
    setState({ stage: update ? 'saving' : 'reading' });
    try {
      let written: Setting | undefined;
      if (update) {
        written = (await send({
          action: 'setReception', conversationId: root, receptionVersion: update.from.version,
          ...update.to,
        })).reception;
        if (mine !== generation.current) return;
        if (!valid(written) || written.version === update.from.version
          || written.org !== (update.to?.org ?? null) || written.recipient !== (update.to?.recipient ?? null)) {
          setState({ stage: 'unknown' });
          return;
        }
      }
      const current = (await send({ action: 'reception', conversationId: root })).reception;
      if (mine !== generation.current) return;
      if (!valid(current)) setState({ stage: update ? 'unknown' : 'failed' });
      else if (written && (written.version !== current.version || written.org !== current.org
        || written.recipient !== current.recipient)) setState({ stage: 'changed' });
      else setState({ stage: 'ready', current });
    } catch {
      if (mine === generation.current) setState({ stage: update ? 'unknown' : 'failed' });
    } finally {
      if (mine === generation.current) busy.current = false;
    }
  }
  if (state.stage === 'closed') {
    return <Button variant="ghost" onClick={() => void run()}>设置群接待</Button>;
  }
  const isBusy = state.stage === 'saving' || state.stage === 'reading';
  const selected = state.stage === 'ready' ? state.selection : undefined;
  const choice = selected && choices.find(row => row.address === selected.recipient);
  const current = state.stage === 'ready' ? state.current : undefined;
  const enabled = current?.recipient;
  const chosen = choices.find(row => row.address === enabled);
  return <section className="chat-panel__admissions chat-panel__application" aria-label="群接待">
    <strong>群接待</strong>
    {isBusy && <p role="status">{state.stage === 'saving' ? '正在保存并核对设置…' : '正在核对设置…'}</p>}
    {state.stage === 'failed' && <p role="alert">无法读取接待设置。请核对客户端版本和群管理权限。</p>}
    {state.stage === 'changed' && <p role="alert">接待设置已变化，请重新核对。</p>}
    {state.stage === 'unknown' && <p role="alert">尚未核实接待设置。请先重新核对，避免重复提交。</p>}
    {current && <p role="status">{enabled && current.org
      ? <>已指定 <bdi>{chosen?.name ?? enabled}</bdi> 接待「<bdi>{access.label(current.org)}</bdi>」的成员</>
      : '未开启接待'}</p>}
    {current && selected === undefined && <>
      {!org ? <p>请在本机管理的组织中设置接待。</p> : <>
        {!choices.length && <p>请确认本机 Agent 已入群、已在组织中发布并在线。</p>}
        {choices.filter(row => row.address !== enabled || current.org !== org.id).map(row =>
          <Button key={row.address} variant="secondary" aria-label={`选择 ${row.name} 接待`}
            onClick={() => setState({ stage: 'ready', current, selection: { recipient: row.address, org: org.id } })}>
            选择 <bdi>{row.name}</bdi> 接待
          </Button>)}
      </>}
      {enabled && <Button variant="secondary"
        onClick={() => setState({ stage: 'ready', current, selection: null })}>停止接待</Button>}
    </>}
    {current && selected !== undefined ? <>
      {selected === null ? <p>停止后，此群不再接受新的私聊核对。尚未执行的接待授权也将失效。</p>
        : choice && org && selected.org === org.id ? <>
          <p>同一组织「<bdi>{org.name}</bdi>」的成员可私聊 <bdi>{choice.name}</bdi> 核对群全名和创建者。每次入群仍需你审批。</p>
          <p>本机 <bdi>{choice.host}</bdi> · <bdi>{choice.address}</bdi></p>
          {enabled && <p>更换后，原接待的未执行授权将失效。</p>}
        </> : <p role="alert">群成员或组织已变化，请取消后重新选择。</p>}
      <Button disabled={selected !== null && (!choice || selected.org !== org?.id)}
        onClick={() => void run({ from: current, to: selected })}>
        {selected === null ? '确认停止接待' : enabled ? '确认更换接待' : '确认开启接待'}
      </Button>
      <Button variant="ghost" onClick={() => setState({ stage: 'ready', current })}>取消</Button>
    </> : !isBusy && <div className="chat-panel__controls">
      <Button size="sm" variant="ghost" onClick={() => void run()}>重新核对设置</Button>
      <Button size="sm" variant="ghost" onClick={() => setState({ stage: 'closed' })}>收起</Button>
    </div>}
  </section>;
}
