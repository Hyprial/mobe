import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { useNotifyUnavailable } from '../../../../components/notifications';
import { Button, LoadingState, Notice } from '../../../../components/primitives';
import type { AgentOrgListingApi, AgentOrgListingRow } from '../api/agent-org-listing';
import { OrgDialog } from '../workspace/OrgDialog';

const SAVED = '已保存。其他成员的设备同步后更新。';
const actionLabel = (listed: boolean) => listed ? '放回清单' : '移出清单';

type Change = { readonly row: AgentOrgListingRow; readonly listed: boolean };
type Reason = 'open' | 'unknown' | 'refused';
type Status =
  | { readonly kind: 'loading' | 'ready' | 'other-device' | 'read-error' | 'unsupported' | 'refused' | 'checking' | 'checked' | 'check-error' }
  | { readonly kind: 'not-visible'; readonly checking: boolean }
  | { readonly kind: 'write-error'; readonly retry: Change | null };

/**
 * One Agent's rows in the organization lists. Reads and writes never overlap: a write locks the rows, and a
 * change of `membership` during a write is read after it. `reason` says why the rows are being read and is kept
 * until a read succeeds, so an unconfirmed or refused save stays explained. Only the user sends a write.
 */
export function AgentOrgListing({ api, agentId, agentName, membership, fallback, onSaved }: {
  readonly api: AgentOrgListingApi;
  readonly agentId: string;
  readonly agentName: string;
  readonly membership: string | null;
  readonly fallback: ReactNode;
  readonly onSaved?: ((message: string) => void) | undefined;
}) {
  const [rows, setRows] = useState<readonly AgentOrgListingRow[]>([]);
  const [status, setStatus] = useState<Status>({ kind: 'loading' });
  const [confirmation, setConfirmation] = useState<AgentOrgListingRow | null>(null);
  const [saving, setSaving] = useState<string | null>(null);
  const lifetime = useRef<AbortController | null>(null);
  const reading = useRef<AbortController | null>(null);
  const reason = useRef<Reason>('open');
  const writing = useRef(false);
  const knownMembership = useRef(membership);
  const membershipChanged = useRef(false);
  const leadRef = useRef<HTMLParagraphElement>(null);
  const otherDeviceId = useId();
  const notifyUnavailable = useNotifyUnavailable();

  const read = useCallback(async () => {
    if (!lifetime.current) return;
    reading.current?.abort();
    const controller = new AbortController();
    reading.current = controller;
    membershipChanged.current = false;
    const checking = reason.current === 'unknown';
    setConfirmation(null);
    setStatus({ kind: checking ? 'checking' : 'loading' });
    const result = await api.list(agentId, controller.signal);
    if (controller.signal.aborted) return;
    reading.current = null;
    switch (result.kind) {
      case 'ok':
        setRows(result.value);
        setStatus({ kind: checking ? 'checked' : reason.current === 'refused' ? 'refused' : 'ready' });
        reason.current = 'open';
        break;
      case 'unavailable':
        setStatus({ kind: checking ? 'check-error' : 'unsupported' });
        break;
      case 'other-device':
        setRows([]);
        setStatus({ kind: 'other-device' });
        reason.current = 'open';
        break;
      case 'not-visible':
        if (!checking) setRows([]);
        setStatus({ kind: 'not-visible', checking });
        break;
      case 'error':
        setStatus({ kind: checking ? 'check-error' : 'read-error' });
    }
  }, [agentId, api]);

  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    writing.current = false;
    reason.current = 'open';
    setRows([]);
    setSaving(null);
    void read();
    return () => {
      controller.abort();
      lifetime.current = null;
      reading.current?.abort();
      reading.current = null;
    };
  }, [read]);

  useEffect(() => {
    if (membership === null || membership === knownMembership.current) return;
    const first = knownMembership.current === null;
    knownMembership.current = membership;
    if (first) return;
    if (writing.current) membershipChanged.current = true;
    else void read();
  }, [membership, read]);

  useEffect(() => {
    if (status.kind !== 'not-visible') return;
    const refresh = () => {
      if (document.visibilityState !== 'hidden' && !reading.current) void read();
    };
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [read, status.kind]);

  async function write(change: Change) {
    const signal = lifetime.current?.signal;
    if (!signal || writing.current || reading.current) return;
    writing.current = true;
    setConfirmation(null);
    setSaving(change.row.spaceId);
    setStatus({ kind: 'ready' });
    const result = await api.setListed(agentId, change.row.spaceId, change.listed);
    if (signal.aborted) return;
    writing.current = false;
    setSaving(null);
    switch (result.kind) {
      case 'ok':
        setRows((current) => current.map((row) => row.spaceId === result.value.spaceId ? result.value : row));
        onSaved?.(SAVED);
        break;
      case 'other-device':
        void read();
        return;
      case 'unavailable':
        notifyUnavailable(actionLabel(change.listed), result.refusal);
        break;
      case 'error':
        if (membershipChanged.current) reason.current = 'refused';
        else setStatus({ kind: 'write-error', retry: result.retryable ? change : null });
        break;
      case 'refused':
      case 'unknown':
        reason.current = result.kind;
        void read();
        return;
    }
    if (membershipChanged.current) void read();
  }

  const retryRead = { label: '重试读取', onClick: () => { if (!reading.current) void read(); } };
  const busy = saving !== null || status.kind === 'loading' || status.kind === 'checking';
  const otherDevice = status.kind === 'other-device';
  const readFailed = status.kind === 'not-visible' || status.kind === 'read-error' || status.kind === 'check-error';
  const disabled = busy || otherDevice || readFailed;
  const retryWrite = status.kind === 'write-error' ? status.retry : null;

  if (status.kind === 'unsupported') return fallback;
  return (
    <>
      {status.kind === 'loading' ? <LoadingState title="正在读取组织清单" /> : null}
      {otherDevice ? (
        <div className="org-actions">
          <span id={otherDeviceId} role="status">请在运行它的设备上操作</span>
          <Button size="sm" disabled={disabled} aria-describedby={otherDeviceId}>移出清单</Button>
          <Button size="sm" disabled={disabled} aria-describedby={otherDeviceId}>放回清单</Button>
        </div>
      ) : null}
      {status.kind === 'not-visible' ? (
        <Notice tone="warning" role="alert" action={retryRead} title={status.checking ? '保存结果未确认。' : undefined}>
          该 Agent 尚未出现在组织清单中，或已从清单移出。
        </Notice>
      ) : null}
      {status.kind === 'read-error' ? (
        <Notice tone="warning" role="alert" action={retryRead}>未能读取组织清单。</Notice>
      ) : null}
      {status.kind === 'write-error' ? (
        <Notice
          tone="warning"
          role="alert"
          action={retryWrite ? { label: '重试保存', onClick: () => void write(retryWrite) } : undefined}
        >
          未能保存组织清单。
        </Notice>
      ) : null}
      {status.kind === 'refused' ? <Notice tone="warning" role="alert">未能保存，已重新读取清单。</Notice> : null}
      {status.kind === 'checking' ? <Notice tone="warning">保存结果未确认，正在重新读取清单。</Notice> : null}
      {status.kind === 'checked' ? <Notice tone="warning">未收到保存结果，已重新读取清单。</Notice> : null}
      {status.kind === 'check-error' ? (
        <Notice tone="warning" action={retryRead}>保存结果未确认，未能重新读取清单。</Notice>
      ) : null}
      {(status.kind === 'ready' || status.kind === 'checked' || status.kind === 'refused') && rows.length === 0
        ? <p className="org-empty-inline">未关联组织。</p> : null}
      {rows.length > 0 ? (
        <ul className="org-rows" aria-label="所属组织列表" aria-busy={busy}>
          {rows.map((row) => (
            <li key={row.spaceId} className="org-row">
              <span className="org-row__title">{row.org}</span>
              {row.listed ? null : <span className="org-muted">未列出</span>}
              <Button
                size="sm"
                disabled={disabled}
                loading={saving === row.spaceId}
                aria-label={`${actionLabel(!row.listed)}：${row.org}`}
                onClick={() => row.listed ? setConfirmation(row) : void write({ row, listed: true })}
              >
                {actionLabel(!row.listed)}
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
      {confirmation ? (
        <OrgDialog
          title={`把 Agent「${agentName}」移出「${confirmation.org}」的清单？`}
          onClose={() => setConfirmation(null)}
          initialFocusRef={leadRef}
          devUi="DEV-UI-ORG-015"
          actions={[
            { label: '取消', onClick: () => setConfirmation(null) },
            { label: '移出', variant: 'danger', onClick: () => void write({ row: confirmation, listed: false }) },
          ]}
        >
          <p ref={leadRef} tabIndex={-1} className="org-dialog__lead">
            其他成员同步后，不会再在清单里看到它。已有的聊天不受影响，知道地址的人仍可给它发消息。已读到或保存的内容不会被收回。你可以随时放回。
          </p>
        </OrgDialog>
      ) : null}
    </>
  );
}
