/*
 * Decision record (GUI rework P3 layer C, 2026-12-09; P3-plan §1.4 子组织, §3 删除子组织, OC7):
 * - Deleting an organisation is two steps: the dialog reads the `org.delete` preview once on open (other
 *   affected devices, managing device, irreversible), the owner types the name, and the confirmation carries the
 *   preview's `operationId`. Use the same flow from the root organisation settings and the sub-organisation sheet.
 * - A preview whose phase is not pending-confirmation resumes an earlier delete and says so; a preview already
 *   `complete` counts as deleted. `OPERATION_CONFLICT` (it still has sub-organisations) and the other refusals
 *   show the data layer's text. A known failure rereads the preview and clears the typed name. An unknown
 *   result retires the confirmation and asks the owner to verify the list.
 * - Reads and writes go through the gateway labelled with the pressed control, so an unavailable result is one
 *   toast and closes the dialog. The dialog cannot be dismissed while a request runs; a reply after it closed is
 *   dropped. The preview is requested once per open, also under React's doubled mount effects.
 */
import { useEffect, useId, useRef, useState } from 'react';
import { Dialog, Field, Notice } from '../../../../components/primitives';
import { useOrgDomain } from '../domain/context';
import { ORG_COPY } from '../domain/copy';
import { canDeleteSubOrg } from '../domain/roster/access';
import type { OrgDeletePreview } from '../domain/types';
import './org-dialogs.css';

export interface DeleteOrgDialogProps {
  readonly orgId: string;
  readonly orgName: string;
  readonly target: 'org' | 'sub-org';
  readonly onDeleted: () => void;
  readonly onClose: () => void;
}

type Reread = 'idle' | 'loading' | 'done' | 'failed';

export function DeleteOrgDialog({ orgId, orgName, target, onDeleted, onClose }: DeleteOrgDialogProps) {
  const domain = useOrgDomain();
  const targetLabel = target === 'org' ? '组织' : '子组织';
  const fieldId = useId();
  const [preview, setPreview] = useState<OrgDeletePreview | null>(null);
  const [typed, setTyped] = useState('');
  const [message, setMessage] = useState<string | null>(null);
  const [unknown, setUnknown] = useState(false);
  const [reread, setReread] = useState<Reread>('idle');
  const [busy, setBusy] = useState(false);
  const requested = useRef(false);
  const inFlight = useRef(false);
  const alive = useRef(true);
  const matches = typed.trim() === orgName;

  const loadPreview = async (afterFailure: boolean) => {
    const result = await domain.labelled(`删除${targetLabel}`).previewDelete(orgId);
    if (!alive.current) return;
    if (result.kind === 'unavailable') {
      onClose();
    } else if (result.kind === 'ok') {
      if (result.value.phase === 'complete') {
        onDeleted();
        return;
      }
      setPreview(result.value);
      if (afterFailure) setReread('done');
    } else if (result.kind === 'failed') {
      if (afterFailure) setReread('failed');
      else setMessage(result.message);
    }
  };

  useEffect(() => {
    alive.current = true;
    if (!requested.current) {
      requested.current = true;
      void loadPreview(false);
    }
    return () => {
      alive.current = false;
    };
  }, []);

  const confirm = async () => {
    if (inFlight.current || preview === null || !matches) return;
    if (target === 'sub-org' && !canDeleteSubOrg(domain.currentSnapshot(), orgId, orgName)) {
      onClose();
      return;
    }
    inFlight.current = true;
    setBusy(true);
    try {
      const result = await domain.labelled('确认删除').deleteOrg(orgId, preview.operationId);
      if (!alive.current || result.kind === 'unavailable') return;
      if (result.kind === 'ok' || result.kind === 'submitted') {
        onDeleted();
        return;
      }
      setMessage(result.message ?? null);
      setPreview(null);
      setTyped('');
      if (result.kind === 'failed' && result.unknown) {
        setUnknown(true);
        return;
      }
      setReread('loading');
      await loadPreview(true);
    } finally {
      inFlight.current = false;
      if (alive.current) setBusy(false);
    }
  };

  const dismiss = () => {
    if (!inFlight.current) onClose();
  };
  const loading = preview === null && (reread === 'loading' || (reread === 'idle' && message === null));

  return (
    <Dialog
      open
      title={`删除${targetLabel} ${orgName}`}
      description="删除后不能恢复；不安全的删除会被拒绝。"
      onClose={dismiss}
      closeLabel="关闭"
      className="org-manage-dialog"
      actions={[
        { label: '取消', onClick: dismiss, disabled: busy },
        {
          label: '确认删除',
          variant: 'danger',
          loading: busy,
          disabled: busy || preview === null || !matches,
          onClick: () => void confirm(),
        },
      ]}
    >
      {preview ? (
        <>
          {preview.phase !== 'pending-confirmation' ? (
            <Notice tone="warning">{ORG_COPY.deleteResume(preview.phase)}</Notice>
          ) : reread === 'done' ? (
            <Notice tone="warning">{ORG_COPY.deletePreviewReread}</Notice>
          ) : null}
          <dl className="org-manage-dialog__facts">
            <div>
              <dt>其他受影响的设备</dt>
              <dd>
                {preview.devices.length > 0 ? (
                  <ul className="org-manage-dialog__devices">
                    {preview.devices.map((device) => <li key={device}>{device}</li>)}
                  </ul>
                ) : '没有其他设备'}
              </dd>
            </div>
            <div>
              <dt>管理设备</dt>
              <dd>{preview.authority ?? '未知'}</dd>
            </div>
            {preview.irreversible ? (
              <div>
                <dt>能否恢复</dt>
                <dd>删除后不能恢复</dd>
              </div>
            ) : null}
          </dl>
        </>
      ) : loading ? <p role="status">正在读取预览…</p> : null}
      <Field label={`输入${targetLabel}名确认`} htmlFor={fieldId} hint={ORG_COPY.typeNameToConfirm(orgName)} required>
        <input
          id={fieldId}
          className="org-manage-dialog__input"
          value={typed}
          autoComplete="off"
          spellCheck={false}
          disabled={busy || preview === null}
          onChange={(event) => setTyped(event.target.value)}
        />
      </Field>
      {message ? (
        <Notice tone={unknown ? 'warning' : 'danger'} role="alert">
          {reread === 'failed' ? `${message} ${ORG_COPY.deletePreviewRereadFailed}` : message}
        </Notice>
      ) : null}
    </Dialog>
  );
}
