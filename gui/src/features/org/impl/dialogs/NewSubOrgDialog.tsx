/*
 * Decision record (GUI rework P3 layer C, 2026-12-09; P3-plan §1.4 子组织, §3 新建子组织):
 * - Only a name, with the same rules as creating an organisation; the lead is the creator, so there is no lead
 *   picker. The write is `org.create {name, spaceId, parent}` through the gateway labelled 新建子组织, so an unavailable
 *   result is one toast naming the control.
 * - `AUTHORITY_REQUIRED` means this computer is not the root owner's managing device; the dialog says where it can
 *   be done and keeps the draft. Any other failure keeps the draft with its reason; an unknown result says the
 *   request may have gone out and does not retry by itself. A second press while one is running does nothing.
 * - A sub-organisation that was saved but not finished (#1672) is completed by sending the same space ID, name and
 *   parent again. The outcome that asks for the second press shows the daemon's cause below it and is shown only
 *   while the field and the parent are the ones that were sent. The space ID stays with them while the field is
 *   edited; another name or parent gets its own ID, because the daemon refuses a saved ID under a new name. The
 *   field is read-only while a request runs, so an answer always belongs to the name on screen.
 * - On success the dialog closes and the caller toasts; the list refreshes from the data layer.
 */
import { useEffect, useId, useRef, useState } from 'react';
import { Dialog, Field, Notice } from '../../../../components/primitives';
import { useOrgDomain } from '../domain/context';
import { ORG_COPY } from '../domain/copy';
import type { OrgSummary } from '../domain/types';
import { validateOrgName } from '../domain/validation';
import './org-dialogs.css';

export const SUB_ORG_AUTHORITY_REQUIRED = '只能在根组织所有者的管理设备上新建子组织。';

export interface NewSubOrgDialogProps {
  readonly parentId: string;
  readonly parentName: string;
  readonly onCreated: (org: OrgSummary) => void;
  readonly onClose: () => void;
}

interface CreateIntent {
  readonly name: string;
  readonly parentId: string;
  readonly spaceId: string;
}

interface CreateOutcome {
  readonly tone: 'danger' | 'warning';
  readonly text: string;
  readonly repeat?: { readonly cause: string; readonly intent: CreateIntent };
}

export function NewSubOrgDialog({ parentId, parentName, onCreated, onClose }: NewSubOrgDialogProps) {
  const domain = useOrgDomain();
  const fieldId = useId();
  const [name, setName] = useState('');
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [outcome, setOutcome] = useState<CreateOutcome | null>(null);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const createIntent = useRef<CreateIntent | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const submit = async () => {
    if (inFlight.current) return;
    const invalid = validateOrgName(name);
    setFieldError(invalid);
    if (invalid) return;
    const value = name.trim();
    const kept = createIntent.current;
    const intent = kept?.name === value && kept.parentId === parentId
      ? kept
      : { name: value, parentId, spaceId: globalThis.crypto.randomUUID() };
    createIntent.current = intent;
    inFlight.current = true;
    setBusy(true);
    setOutcome(null);
    try {
      const result = await domain.labelled(ORG_COPY.newSubOrgButton).createOrg(value, parentId, intent.spaceId);
      if (!alive.current) return;
      if (result.kind === 'ok') {
        onCreated(result.value);
        return;
      }
      if (result.kind === 'failed') {
        if (result.commitState !== undefined) {
          const text = ORG_COPY.createToRepeat[result.commitState](ORG_COPY.newSubOrgButton);
          setOutcome({ tone: 'warning', text, repeat: { cause: result.message, intent } });
        } else if (result.unknown) setOutcome({ tone: 'warning', text: result.message });
        else if (result.code === 'AUTHORITY_REQUIRED') setOutcome({ tone: 'danger', text: SUB_ORG_AUTHORITY_REQUIRED });
        else setOutcome({ tone: 'danger', text: `新建子组织未完成：${result.message}` });
      }
    } catch {
      if (alive.current) setOutcome({ tone: 'warning', text: ORG_COPY.createUnknown });
    } finally {
      inFlight.current = false;
      if (alive.current) setBusy(false);
    }
  };

  const repeat = outcome?.repeat;
  const outcomeHolds = repeat === undefined || (repeat.intent.name === name.trim() && repeat.intent.parentId === parentId);

  return (
    <Dialog
      open
      title={`在 ${parentName} 下新建子组织`}
      description="子组织的设备由根组织管理；你是它的负责人。"
      onClose={onClose}
      closeLabel="关闭"
      className="org-manage-dialog"
      actions={[
        { label: '取消', onClick: onClose },
        { label: ORG_COPY.newSubOrgButton, variant: 'primary', loading: busy, disabled: busy, onClick: () => void submit() },
      ]}
    >
      <Field
        label="子组织名称"
        htmlFor={fieldId}
        hint="名称仅用于显示，不改变组织 ID。可使用中文、空格和标点。"
        error={fieldError ?? undefined}
        required
      >
        <input
          id={fieldId}
          className="org-manage-dialog__input"
          value={name}
          readOnly={busy}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => {
            setName(event.target.value);
            setFieldError(null);
          }}
          onKeyDown={(event) => {
            if (event.key === 'Enter') {
              event.preventDefault();
              void submit();
            }
          }}
        />
      </Field>
      {outcome && outcomeHolds ? (
        <Notice tone={outcome.tone} role="alert">
          {outcome.text}
          {repeat ? <p className="org-manage-dialog__note">{repeat.cause}</p> : null}
        </Notice>
      ) : null}
    </Dialog>
  );
}
