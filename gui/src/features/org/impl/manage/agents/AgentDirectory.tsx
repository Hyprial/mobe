import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Button, Dialog, ListRow, Notice } from '../../../../../components/primitives';
import type { DirectoryTarget, ManagedAgents } from '../../api/managed-agents';
import { useOrgDomain } from '../../domain/context';
import './agent-directory.css';

type Choices = Awaited<ReturnType<ManagedAgents['candidates']>>;
type State =
  | { kind: 'closed' | 'loading' | 'reloading' | 'error' | 'changed' | 'unknown' | 'unknown-listed' }
  | { kind: 'choose' | 'saving'; rows: Choices; selected?: Choices[number] };

interface DirectoryProps {
  readonly target: DirectoryTarget;
  readonly name: string;
  readonly onCreate?: () => void;
}

export function AgentDirectory({ target, name, onCreate }: DirectoryProps) {
  const { managedAgents, snapshot, gateway } = useOrgDomain();
  const [view, setView] = useState<State>({ kind: 'closed' });
  const [message, setMessage] = useState('');
  const trigger = useRef<HTMLButtonElement>(null);
  const restoreFocus = useRef(false);
  const pending = useRef<AbortController | null>(null);
  const entries = snapshot.orgAgentDirectory?.[target.id];
  const status = snapshot.orgAgentDirectoryStatus?.[target.id];
  const saving = view.kind === 'saving';
  const choosing = view.kind === 'choose' || view.kind === 'saving';
  const selected = choosing ? view.selected : undefined;

  useLayoutEffect(() => () => {
    pending.current?.abort();
    pending.current = null;
  }, []);

  useEffect(() => {
    if (view.kind !== 'closed' || !restoreFocus.current) return;
    restoreFocus.current = false;
    trigger.current?.focus({ preventScroll: true });
  }, [view.kind]);

  function cancel() {
    if (saving) return;
    pending.current?.abort();
    pending.current = null;
    setView({ kind: 'closed' });
  }

  async function open() {
    if (!managedAgents || pending.current) return;
    restoreFocus.current = true;
    const request = new AbortController();
    pending.current = request;
    setView({ kind: view.kind === 'closed' ? 'loading' : 'reloading' });
    setMessage('');
    try {
      const rows = await managedAgents.candidates(target, request.signal);
      if (!request.signal.aborted) setView({ kind: 'choose', rows });
    } catch {
      if (!request.signal.aborted) setView({ kind: 'error' });
    } finally {
      if (pending.current === request) pending.current = null;
    }
  }

  async function submit() {
    if (!managedAgents || pending.current || view.kind !== 'choose' || !view.selected) return;
    const request = new AbortController();
    pending.current = request;
    setView({ ...view, kind: 'saving' });
    try {
      const result = await managedAgents.include(target, view.selected, request.signal);
      if (request.signal.aborted) return;
      if (result === 'added' || result === 'already-listed') {
        setView({ kind: 'closed' });
        setMessage(result === 'added' ? `已将 ${view.selected.name} 添加到 ${name}` : '这个 Agent 已在组织名录中。');
      } else {
        setView({ kind: result });
      }
      if (result !== 'changed') void gateway.refresh(target.id);
    } finally {
      if (pending.current === request) pending.current = null;
    }
  }

  return (
    <>
      <div className="org-manage__actions">
        <Button ref={trigger} variant="primary" size="sm" disabled={!managedAgents || view.kind !== 'closed'}
          loading={view.kind === 'loading'} onClick={() => void open()}>添加 Agent</Button>
        {view.kind === 'loading' ? <Button size="sm" onClick={cancel}>取消读取</Button> : null}
      </div>
      {message ? <Notice role="status">{message}</Notice> : null}
      {status !== 'ok' || !entries ? (
        <Notice tone="warning" action={{ label: '刷新名录', onClick: () => void gateway.refresh(target.id) }}>
          {entries?.length ? '名录可能不完整。' : '暂时无法确认完整名录。'}
        </Notice>
      ) : entries.length === 0 ? <p className="org-manage__hint">组织名录中还没有 Agent。</p> : null}
      {entries?.length ? (
        <ul className="org-manage__list">
          {entries.map(agent => (
            <li key={agent.chatTargetId ?? agent.id}>
              <ListRow title={agent.name} subtitle={`${agent.ownerLabel} · ${agent.id}`}
                meta={agent.presence === 'online' ? '在线' : agent.presence === 'offline' ? '离线'
                  : agent.runState === 'running' ? '运行中' : agent.runState === 'stopped' ? '已停止' : '状态待确认'} />
            </li>
          ))}
        </ul>
      ) : null}
      {view.kind !== 'closed' && view.kind !== 'loading' ? (
        <Dialog open title="添加 Agent" description={`组织 · ${name}`} onClose={cancel}
          closeOnEscape={!saving} closeOnBackdrop={!saving} className="org-manage-dialog"
          actions={[
            { label: '取消', disabled: saving, onClick: cancel },
            ...(choosing && view.rows.length ? [{ label: '确认添加', variant: 'primary' as const,
              disabled: !selected || saving, loading: saving, onClick: () => void submit() }] : []),
          ]}>
          <p className="org-agents__identity">当前账号 · {target.owner}</p>
          {choosing && view.rows.length ? (
            <fieldset disabled={saving} className="org-agents__choices">
              <legend>选择本机的 Agent</legend>
              {view.rows.map(row => (
                <label key={row.uri}>
                  <input type="radio" name="org-agent" value={row.agentId} checked={selected?.uri === row.uri}
                    onChange={() => setView({ kind: 'choose', rows: view.rows, selected: row })} />
                  <span><strong>{row.name}</strong><small>{row.agentId}</small></span>
                </label>
              ))}
            </fieldset>
          ) : null}
          {choosing && !view.rows.length ? <p>本机暂无可添加的 Agent。</p> : null}
          {view.kind === 'reloading' ? <p role="status">正在核对本机的 Agent…</p> : null}
          {view.kind === 'error' || view.kind === 'changed' ? (
            <Notice tone="warning" action={{ label: '重新读取', onClick: () => void open() }}>
              {view.kind === 'error' ? '未能读取可添加的 Agent。' : '无法确认原选择，请重新核对组织、账号和 Agent。'}
            </Notice>
          ) : null}
          {view.kind === 'unknown' || view.kind === 'unknown-listed' ? (
            <Notice tone="warning">{view.kind === 'unknown-listed'
              ? '未收到确认，添加结果待核实。重新读取时，这个 Agent 已在目标名录中。'
              : '未收到确认，添加结果待核实。请先刷新原组织的名录。'}</Notice>
          ) : null}
          {view.kind === 'choose' && onCreate ? (
            <Button onClick={() => { restoreFocus.current = false; cancel(); onCreate(); }}>创建 Agent</Button>
          ) : null}
        </Dialog>
      ) : null}
    </>
  );
}
