/**
 * Decision record (#1896, 2026-12-23):
 * - `ReviewApplications` only polls while an application is `approved` or while bounded recheck retries are
 *   in progress (no resident polling per `d-gui-push-polls`).
 * - A transient `list` failure during auto-refresh retains the last known rows, disables approve/revoke
 *   actions, shows a rechecking notice, and retries with strictly increasing backoff (4s, 8s, 16s). Only
 *   after retries are exhausted does it clear rows and show the failure alert with manual refresh.
 * - When `approve` or `revoke` itself fails (unknown outcome / lost receipt), it never resends the write;
 *   it only re-reads `list` to observe authoritative server state.
 * - `GroupPanel` keys `ReviewApplications` by group id (`key={model.id}`) so switching groups remounts it;
 *   unmount clears timers and flips `alive` to ignore late responses.
 */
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

const POLL_INTERVAL_MS = 3_000;
const RECHECK_DELAYS_MS = [4_000, 8_000, 16_000] as const;

export type Review = { send: Invoke; refresh: () => void; label: (uri: string) => string };

function ApprovalTimer({ expiresAt, rechecking }: { expiresAt: number; rechecking: boolean }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const tick = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(tick);
  }, []);
  const seconds = Math.ceil((expiresAt - now) / 1000);
  if (rechecking) {
    return <span role="timer">{seconds > 0 ? `剩余 ${seconds} 秒` : '已超过 60 秒'}</span>;
  }
  return <span role="timer">{seconds > 0 ? `剩余 ${seconds} 秒 · 自动刷新中` : '正在核对最终结果…'}</span>;
}

export function ReviewApplications({ root, review }: { root: string; review: Review }) {
  const [rows, setRows] = useState<Item[]>();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [recheckAttempt, setRecheckAttempt] = useState(0);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const lock = useRef(false);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const poll = useEffectEvent(() => { void run('list', undefined, 'auto'); });
  const rechecking = recheckAttempt > 0;
  const actionsDisabled = busy || rechecking;

  useEffect(() => {
    if (busy || failed) return;
    const delay = recheckAttempt > 0
      ? RECHECK_DELAYS_MS[recheckAttempt - 1]
      : rows?.some(row => row.state === 'approved')
        ? POLL_INTERVAL_MS
        : undefined;
    if (delay === undefined) return;
    const timer = window.setTimeout(poll, delay);
    return () => window.clearTimeout(timer);
  }, [rows, busy, failed, recheckAttempt]);

  async function run(
    action: 'approve' | 'list' | 'revoke',
    request?: string,
    mode: 'manual' | 'auto' = 'manual',
  ) {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    if (mode === 'manual') {
      setFailed(false);
      setActionNotice(null);
    }
    let mutationFailed = false;
    if (action !== 'list') {
      try {
        await review.send({ action, request, conversationId: root });
      } catch {
        mutationFailed = true;
      }
      if (!alive.current) return;
    }
    try {
      const result = await review.send({ action: 'list', conversationId: root });
      if (!alive.current) return;
      setRows(result.items);
      setFailed(false);
      setRecheckAttempt(0);
      if (mutationFailed && request) {
        const updated = result.items.find(row => row.request === request);
        const applied = action === 'approve'
          ? updated?.state === 'approved' || updated?.state === 'consumed'
          : updated?.state === 'revoked';
        setActionNotice(applied ? null : '上次操作未收到回执，已重新核对申请列表。');
      } else if (mode === 'auto') {
        setActionNotice(null);
      }
      if (result.items.some(row => row.state === 'consumed'
        && !rows?.some(old => old.request === row.request && old.state === 'consumed'))) {
        review.refresh();
      }
    } catch {
      if (!alive.current) return;
      const canRecheck = rows !== undefined && (mode === 'auto' || action !== 'list');
      if (canRecheck) {
        const nextAttempt = (mode === 'auto' ? recheckAttempt : 0) + 1;
        if (nextAttempt <= RECHECK_DELAYS_MS.length) {
          setRecheckAttempt(nextAttempt);
          setFailed(false);
          return;
        }
      }
      setRecheckAttempt(0);
      setFailed(true);
      setRows(undefined);
    } finally {
      if (alive.current) {
        lock.current = false;
        setBusy(false);
      }
    }
  }

  return <>
    <Button variant="ghost" disabled={busy} onClick={() => void run('list')}>
      {rows || failed ? '刷新申请' : '审批入群申请'}
    </Button>
    {rechecking && <p role="status">暂时未同步最新审批状态，正在重新核对…</p>}
    {actionNotice && !failed && !rechecking && <p role="status">{actionNotice}</p>}
    {failed && <p role="alert">暂时无法确认审批状态。请刷新申请后再操作。</p>}
    {rows && <section className="chat-panel__admissions" aria-label="入群申请">
      <p>群编号 <code>{root}</code></p>
      {!rows.length && <p>暂时没有入群申请</p>}
      {rows.map(row => <div className="chat-panel__application" key={row.request}>
        <p>{row.applicant} 申请加入「{row.title}」</p>
        <p>接待 Agent · {review.label(row.recipient)}</p>
        <p role="status">{labels[row.state] ?? '状态未知'}</p>
        {row.state === 'approved' && <ApprovalTimer expiresAt={row.expiresAt} rechecking={rechecking} />}
        {row.state === 'expired' && <p>接待 Agent 在 60 秒内未完成加人。请确认它能正常回复，再请申请人重新申请。</p>}
        {row.state === 'pending' && <Button disabled={actionsDisabled}
          onClick={() => void run('approve', row.request)}>预批一次（60 秒）</Button>}
        {(row.state === 'approved' || row.state === 'pending') && <Button variant="ghost" disabled={actionsDisabled}
          onClick={() => void run('revoke', row.request)}>撤销</Button>}
      </div>)}
    </section>}
  </>;
}
