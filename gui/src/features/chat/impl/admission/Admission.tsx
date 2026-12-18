import { useEffect, useEffectEvent, useId, useRef, useState } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { Button, Field } from '../../../../components/primitives';

type Invoke = NonNullable<NonNullable<GuiCapabilities['groupAdmin']>['admission']>;
type Item = Awaited<ReturnType<Invoke>>['items'][number];
export type Apply = { send: Invoke; org: string; owner: string; machine: string };

export function ApplyForGroup({ via, recipient, name }: {
  via: Apply; recipient: string; name: string;
}) {
  const [step, setStep] = useState<'closed' | 'input' | 'confirm' | 'pending' | 'sent' | 'unknown'>('closed');
  const [title, setTitle] = useState('');
  const [root, setRoot] = useState('');
  const locked = useRef(false);
  const field = useId();
  async function submit() {
    if (locked.current || step !== 'confirm') return;
    locked.current = true;
    setStep('pending');
    try {
      await via.send({ action: 'apply', conversationId: root, title, org: via.org,
        request: crypto.randomUUID().replaceAll('-', ''), recipient, confirm: true });
      setStep('sent');
    } catch {
      setStep('unknown');
    }
  }
  if (step === 'closed') return <Button size="sm" aria-label={`申请加入服务群，由 ${name} 接待`}
    onClick={() => setStep('input')}>申请加入服务群</Button>;
  if (step === 'sent') return <p className="chat-new__application" role="status">
    已提交「{title}」的入群申请，由 {name} 接待。请等待管理员预批。
  </p>;
  if (step === 'unknown') return <p className="chat-new__application" role="alert">
    未确认「{title}」的申请结果（接待 Agent · {name}）。请先让管理员核对申请列表和群编号，避免重复提交。
  </p>;
  const editing = step === 'input';
  return <div className="chat-panel__form chat-new__application" role="group" aria-label={`申请加入服务群，由 ${name} 接待`}>
    <p>接待 Agent · {name} · {via.owner} · {via.machine}</p>
    <Field label="完整群名" htmlFor={field}>
      <input id={field} className="ui-input" value={title} disabled={!editing} maxLength={200}
        onChange={event => setTitle(event.target.value)} />
    </Field>
    <Field label="群编号（请向管理员索取）" htmlFor={field + '-root'}>
      <input id={field + '-root'} className="ui-input" value={root} disabled={!editing}
        onChange={event => setRoot(event.target.value.trim())} />
    </Field>
    {editing ? <>
      <Button disabled={!title.trim() || !root.startsWith('g.')} onClick={() => setStep('confirm')}>核对申请</Button>
      <Button variant="ghost" onClick={() => setStep('closed')}>取消</Button>
    </> : <>
      <p>确认申请加入「{title}」并由 {name} 接待？管理员预批后，系统会将这条申请私下交给该 Agent 执行。</p>
      <Button disabled={step === 'pending'} onClick={() => void submit()}>确认并发送申请</Button>
      <Button variant="ghost" disabled={step === 'pending'} onClick={() => setStep('input')}>返回修改</Button>
    </>}
  </div>;
}

const labels: Record<string, string> = {
  pending: '待预批', approved: '已预批，等待接待 Agent 加人', expired: '已过期', revoked: '已撤销', consumed: '已入群',
};

export type Review = { send: Invoke; refresh: () => void; label: (uri: string) => string };

function ApprovalTimer({ expiresAt }: { expiresAt: number }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const tick = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(tick);
  }, []);
  const seconds = Math.ceil((expiresAt - now) / 1000);
  return <span role="timer">{seconds > 0 ? `剩余 ${seconds} 秒 · 自动刷新中` : '正在核对最终结果…'}</span>;
}

export function ReviewApplications({ root, review }: { root: string; review: Review }) {
  const [rows, setRows] = useState<Item[]>();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const lock = useRef(false);
  const poll = useEffectEvent(() => { void run('list'); });
  useEffect(() => {
    if (busy || !rows?.some(row => row.state === 'approved')) return;
    const timer = window.setTimeout(poll, 3000);
    return () => window.clearTimeout(timer);
  }, [rows, busy]);
  async function run(action: 'approve' | 'list' | 'revoke', request?: string) {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setFailed(false);
    try {
      if (action !== 'list') await review.send({ action, request, conversationId: root });
      const result = await review.send({ action: 'list', conversationId: root });
      setRows(result.items);
      if (result.items.some(row => row.state === 'consumed' &&
        !rows?.some(old => old.request === row.request && old.state === 'consumed'))) review.refresh();
    } catch {
      setFailed(true);
      setRows(undefined);
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return <>
    <Button variant="ghost" disabled={busy} onClick={() => void run('list')}>
      {rows || failed ? '刷新申请' : '审批入群申请'}
    </Button>
    {failed && <p role="alert">暂时无法确认审批状态。请刷新申请后再操作。</p>}
    {rows && <section className="chat-panel__admissions" aria-label="入群申请">
      <p>群编号 <code>{root}</code></p>
      {!rows.length && <p>暂时没有入群申请</p>}
      {rows.map(row => <div className="chat-panel__application" key={row.request}>
        <p>{row.applicant} 申请加入「{row.title}」</p>
        <p>接待 Agent · {review.label(row.recipient)}</p>
        <p role="status">{labels[row.state] ?? '状态未知'}</p>
        {row.state === 'approved' && <ApprovalTimer expiresAt={row.expiresAt} />}
        {row.state === 'expired' && <p>接待 Agent 在 60 秒内未完成加人。请确认它能正常回复，再请申请人重新申请。</p>}
        {row.state === 'pending' && <Button disabled={busy}
          onClick={() => void run('approve', row.request)}>预批一次（60 秒）</Button>}
        {(row.state === 'approved' || row.state === 'pending') && <Button variant="ghost" disabled={busy}
          onClick={() => void run('revoke', row.request)}>撤销</Button>}
      </div>)}
    </section>}
  </>;
}
