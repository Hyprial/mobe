/*
 * Decision record (GUI rework P3 layer C, 2026-12-09; P3-plan §1.4 成员名册, §3 移出成员, P16):
 * - 移出组织 reads the `org.remove` preview once on open (affected devices, tailnet, managing device, impact,
 *   preview version), then the owner types the organisation's name and confirms. The data layer submits only the
 *   preview's `operationId` and `deviceIds` with the tailnet revision; the dialog never builds them.
 * - A stale confirmation shows the latest preview, marks newly affected devices, clears the typed name and asks
 *   for another confirmation (再次确认移除); the old confirmation is never reused.
 * - A confirmed removal shows its stages; the roster changes only on an event or refresh. Only when the
 *   gateway reports `memberStays` does it say that the member is still in the organisation; otherwise 已提交，等待处理.
 * - Inside a sub-organisation removal frees only that seat; the dialog says so.
 * - Reads and writes go through the gateway labelled with the pressed control, so an unavailable result is one
 *   toast and closes the dialog. A reply after the dialog closed is dropped; an in-flight ref blocks double clicks.
 *   An unknown confirmation retires the preview and instructs the owner to verify the roster.
 */
import { useEffect, useId, useRef, useState } from 'react';
import { Dialog, Field, Notice } from '../../../../components/primitives';
import { useOrgDomain } from '../domain/context';
import { ORG_COPY } from '../domain/copy';
import { canConfirmRosterChange } from '../domain/roster/confirmation';
import type { RemovalPreview } from '../domain/types';
import { RemovalPreviewView, RemovalStages } from './RemovalPreviewView';
import './org-dialogs.css';

export interface RemoveMemberDialogProps {
  readonly orgId: string;
  readonly orgName: string;
  readonly person: { readonly id: string; readonly name: string };
  readonly targetCurrent: boolean;
  readonly subSeat: boolean;
  readonly onSubmitted: (text: string) => void;
  readonly onClose: () => void;
}

export const SUB_SEAT_NOTE = '这是子组织：移出只释放这个子组织的席位，对方仍是根组织成员。';

export function RemoveMemberDialog({ orgId, orgName, person, targetCurrent, subSeat, onSubmitted, onClose }: RemoveMemberDialogProps) {
  const domain = useOrgDomain();
  const fieldId = useId();
  const [preview, setPreview] = useState<RemovalPreview | null>(null);
  const [previous, setPrevious] = useState<RemovalPreview | null>(null);
  const [changed, setChanged] = useState(false);
  const [typed, setTyped] = useState('');
  const [message, setMessage] = useState<string | null>(null);
  const [unknown, setUnknown] = useState(false);
  const [submitted, setSubmitted] = useState<'submitted' | 'member-stays' | null>(null);
  const [busy, setBusy] = useState(false);
  const requested = useRef(false);
  const inFlight = useRef(false);
  const alive = useRef(true);
  const confirmLabel = changed ? '再次确认移除' : '确认移除';
  const matches = typed.trim() === orgName;
  const canConfirm = targetCurrent && domain.snapshot.status === 'ready' && matches && preview !== null;
  useEffect(() => {
    if (!targetCurrent && !busy && submitted === null) onClose();
  }, [targetCurrent, busy, submitted, onClose]);

  const loadPreview = async (subject: string) => {
    const result = await domain.labelled(subject).previewRemoveMember(orgId, person.id);
    if (!alive.current) return;
    if (result.kind === 'unavailable') onClose();
    else if (result.kind === 'ok') setPreview(result.value);
    else if (result.kind === 'failed' || result.kind === 'skipped') setMessage(result.message);
  };

  useEffect(() => {
    alive.current = true;
    if (!requested.current) {
      requested.current = true;
      void loadPreview('移出组织');
    }
    return () => {
      alive.current = false;
    };
  }, []);

  const confirm = async () => {
    if (inFlight.current || !canConfirm) return;
    inFlight.current = true;
    setBusy(true);
    setMessage(null);
    try {
      const gateway = domain.labelled(confirmLabel);
      const read = await gateway.refresh(orgId);
      if (!alive.current) return;
      if (read.kind !== 'ok' || !canConfirmRosterChange(domain.snapshot, domain.currentSnapshot(), orgId, person.id)) {
        onClose();
        return;
      }
      const result = await gateway.removeMember(orgId, person.id, preview.revision);
      if (!alive.current || result.kind === 'unavailable') return;
      if (result.kind === 'failed' && result.code === 'stale') {
        setChanged(true);
        setPrevious(preview);
        setPreview(null);
        setTyped('');
        await loadPreview(confirmLabel);
        return;
      }
      if (result.kind === 'ok' || result.kind === 'submitted') {
        const memberStays = result.kind === 'submitted' && result.memberStays === true;
        setSubmitted(memberStays ? 'member-stays' : 'submitted');
        onSubmitted(`移出 ${person.name}：${memberStays ? ORG_COPY.removalUnfinished : ORG_COPY.submitted}`);
        return;
      }
      if (result.kind === 'failed' && result.unknown) {
        setUnknown(true);
        setPreview(null);
        setTyped('');
        setMessage(ORG_COPY.removeUnknown);
        return;
      }
      setMessage(result.message ?? null);
    } finally {
      inFlight.current = false;
      if (alive.current) setBusy(false);
    }
  };

  const dismiss = () => {
    if (!inFlight.current) onClose();
  };

  if (submitted !== null) {
    const unfinished = submitted === 'member-stays';
    return (
      <Dialog
        open
        title={unfinished ? `移出 ${person.name}：还没有完成` : `已提交：移出 ${person.name}`}
        onClose={onClose}
        closeLabel="关闭"
        className="org-manage-dialog"
        actions={[{ label: '知道了', variant: 'primary', onClick: onClose }]}
      >
        <p role="status">{unfinished ? ORG_COPY.removalUnfinished : ORG_COPY.submitted}</p>
        <RemovalStages />
        <p className="org-manage-dialog__note">
          {!targetCurrent ? '成员名册已更新，请核对当前名单。'
            : unfinished ? '处理完成后，名册收到事件或刷新才会更新；在那之前会保留这一行。' : '名册收到事件或刷新后才更新，不会立即删除这一行。'}
        </p>
      </Dialog>
    );
  }

  if (!targetCurrent) return null;
  return (
    <Dialog
      open
      title={`把 ${person.name} 移出 ${orgName}？`}
      description="确认后才移出；超时不会自动重试。"
      onClose={dismiss}
      closeLabel="关闭"
      className="org-manage-dialog"
      actions={[
        { label: '取消', onClick: dismiss, disabled: busy },
        {
          label: confirmLabel,
          variant: 'danger',
          loading: busy,
          disabled: busy || !canConfirm,
          onClick: () => void confirm(),
        },
      ]}
    >
      {subSeat ? <Notice tone="info">{SUB_SEAT_NOTE}</Notice> : null}
      {changed && !unknown ? <Notice tone="warning" role="alert">{ORG_COPY.previewChanged}</Notice> : null}
      {preview ? <RemovalPreviewView preview={preview} previous={previous} /> : message === null ? <p role="status">正在读取移出预览…</p> : null}
      <Field label="输入组织名确认" htmlFor={fieldId} hint={ORG_COPY.typeNameToConfirm(orgName)} required>
        <input
          id={fieldId}
          className="org-manage-dialog__input"
          value={typed}
          autoComplete="off"
          spellCheck={false}
          disabled={busy}
          onChange={(event) => setTyped(event.target.value)}
        />
      </Field>
      {message ? <Notice tone={unknown ? 'warning' : 'danger'} role="alert">{message}</Notice> : null}
    </Dialog>
  );
}
