import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { useNotify } from '../../../../components/notifications';
import { Button, ConfirmDialog, EmptyState, LoadingState } from '../../../../components/primitives';
import { ShellBackButton } from '../../../../components/shell';
import { useOrgDomain } from '../../../org';
import { active, admissionKey, restricted, useDepartures, type Admission, type Departure, type PanelDeparture } from './progress';
import './departure.css';

type Decision = {
  readonly item: Admission;
  readonly title: string;
  readonly onConfirm: () => void;
  readonly onCancel: () => void;
};

function LeaveDialog({ item, title, onConfirm, onCancel }: Decision) {
  const { snapshot } = useOrgDomain();
  const org = snapshot.orgs?.find(org => org.id === item.organization);
  return <ConfirmDialog open title="退出群聊？" tone="danger" confirmLabel="确认退出"
    onCancel={onCancel} onConfirm={() => { onCancel(); onConfirm(); }}
    body={<div className="group-departure__detail">
      <p>群聊　<bdi>{title || item.conversationId}</bdi></p>
      <p>组织　<bdi>{org?.name || item.organization}</bdi></p>
      <p>当前账号　<bdi>{item.account}</bdi></p>
      <p>退出后无法继续查看和发送群消息。仅退出这个群，仍保留组织与私聊。</p>
      <p>若暂时无法连接，本机会先停止访问，其他设备可能仍在群里。连通后继续办理。</p>
    </div>} />;
}

function LeaveButton({ onClick }: { onClick: () => void }) {
  return <Button fullWidth variant="ghost" className="group-departure__leave" onClick={onClick}>退出群聊</Button>;
}

export function LeaveInPanel({ action, title }: { action: PanelDeparture; title: string }) {
  const [open, setOpen] = useState(false);
  if ('refresh' in action) return <Button variant="ghost" onClick={action.refresh}>重新核实群聊身份</Button>;
  return <>
    <LeaveButton onClick={() => setOpen(true)} />
    {open && <LeaveDialog item={action.item} title={title} onCancel={() => setOpen(false)} onConfirm={action.onConfirm} />}
  </>;
}

function heading({ item, uncertain }: Departure): string {
  if (uncertain) return '正在核实本机退出进度';
  switch (item.phase) {
    case 'left': return '已退出群聊';
    case 'removed': return '你已被移出该群';
    case 'waiting': return '本机已停止访问，等待连接后退出';
    case 'verifying': case 'retry': case 'retrying': return '本机已停止访问，正在核实退出结果';
    case 'superseded': return '原来的群聊身份已失效';
    default: return '暂时无法访问';
  }
}

function description({ item, uncertain, unreadable }: Departure): string {
  if (uncertain) return '还没收到本机答复。请核实进度，或取消这次退出。';
  if (unreadable) return '核实你当前的群聊身份后，才能恢复访问。';
  if (item.needsHelp) return '本机已停止访问，其他设备可能仍在群里。请让群主的管理设备上线或请群主移出你。';
  switch (item.phase) {
    case 'unverified': return '请先连接以核实你在这个群的身份';
    case 'superseded': return '正在等待最新成员名单。之前的退出请求不会影响重新加入后的身份。';
    case 'member': case 'rejoined': return '请检查连接和版本。你也可以在本机确认退出这个群。';
    case 'waiting': return '其他设备可能仍在群里。连通后会继续办理，发出前可以取消等待。';
    case 'retry': return '还没有确认退出。重试将继续处理同一次请求。';
    case 'verifying': case 'retrying': return '其他设备可能仍在群里。请保持连接，等待群主的管理设备确认。';
    case 'left': case 'removed': return '你仍在组织中，可以继续私聊。';
  }
}

type BoundProps = {
  capabilities: GuiCapabilities;
  id: string;
  children: ReactNode;
};

export function MemberPanelGuard({ capabilities, id, onClose, children }: BoundProps & { onClose: () => void }) {
  const { rows } = useDepartures(capabilities);
  const blocked = restricted(rows.get(id));
  useLayoutEffect(() => { if (blocked) onClose(); }, [blocked, onClose]);
  return blocked ? null : children;
}

export function MembershipGuard({ capabilities, id, children, onBack }: BoundProps & { onBack: () => void }) {
  const { actions, rows, stale } = useDepartures(capabilities);
  const row = rows.get(id);
  const notify = useNotify();
  const notice = useRef('');
  const blocked = restricted(row);
  const item = row?.item;
  const key = item && admissionKey(item);
  const [choice, setChoice] = useState<{ key: string; source: GuiCapabilities } | null>(null);
  const validChoice = choice && choice.source === capabilities && choice.key === key && item && active(item)
    && !stale && !row?.uncertain && !row?.busy;
  useLayoutEffect(() => {
    if (choice && !validChoice) setChoice(null);
  }, [choice, validChoice]);
  useEffect(() => {
    if (!item || blocked) {
      notice.current = '';
      return;
    }
    const text = row?.error ?? (item.phase === 'rejoined' ? '你已重新加入，之前的退出请求已失效' : '');
    if (text && notice.current !== key + text) {
      notice.current = key + text;
      notify({ tone: row?.error ? 'warning' : 'info', text, autoDismiss: true });
    }
  }, [item, blocked, key, row?.error, notify]);

  const prompt = validChoice && actions && item && <LeaveDialog item={item} title={id} onCancel={() => setChoice(null)}
    onConfirm={() => void actions.act('confirm', item)} />;
  if (!row || !actions || !blocked) return <>{children}{prompt}</>;
  const current = row.item;
  const done = current.phase === 'left' || current.phase === 'removed';
  const busy = !!row.busy;
  return <><section className="chat-view" data-page="chat" data-chat-kind="group" aria-label="群聊状态">
    <header className="chat-view__head"><ShellBackButton /></header>
    <div className="group-departure">
      <div className="group-departure__content">
        {row.busy === 'confirm' ? <LoadingState title="正在核实本机退出进度" />
          : <EmptyState title={heading(row)} description={description(row)} />}
        {!done && <p className="group-departure__identity">群编号　<bdi>{id}</bdi></p>}
        {row.error && <p role="alert" data-inline-feedback="blocking">{row.error}</p>}
        {stale && <p role="status" data-inline-feedback="state">暂时无法读取本机进度，请检查连接。</p>}
        {!done && <div className="group-departure__actions">
          {active(current) && key && !row.uncertain && !stale &&
            <LeaveButton onClick={() => setChoice({ key, source: capabilities })} />}
          {!busy && !stale && (row.uncertain || current.phase === 'retry') &&
            <Button onClick={() => void actions.act(row.uncertain ? 'confirm' : 'retry', current)}>重试这次退出</Button>}
          <Button disabled={busy} loading={row.busy === 'check'} onClick={() => void actions.act('check', current)}>
            重新核实
          </Button>
          {(current.phase === 'waiting' || row.uncertain) && <Button disabled={busy} loading={row.busy === 'cancel'}
            onClick={() => void actions.act('cancel', current)}>取消等待</Button>}
        </div>}
        <Button variant={done ? 'primary' : 'ghost'} onClick={onBack}>返回会话列表</Button>
      </div>
    </div>
  </section>{prompt}</>;
}
