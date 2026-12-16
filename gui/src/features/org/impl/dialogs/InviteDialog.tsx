/*
 * Decision record (GUI organisation invitations, 2026-12-09):
 * - Overview and manage share a recipient-free form and an explicit compatibility choice.
 * - The link is a credential. Keep it in the mounted dialog and copy it only on request.
 */
import { useEffect, useRef, useState } from 'react';
import { Dialog, Notice, Switch } from '../../../../components/primitives';
import { useOrgDomain } from '../domain/context';
import { ORG_COPY } from '../domain/copy';
import type { InviteResult } from '../domain/types';

async function writeClipboard(text: string): Promise<boolean> {
  const clipboard = typeof navigator === 'undefined' ? undefined : navigator.clipboard;
  if (!clipboard?.writeText) return false;
  try {
    await clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

interface InviteOutcome {
  readonly tone: 'danger' | 'warning';
  readonly text: string;
}

export interface InviteDialogProps {
  readonly orgId: string;
  readonly orgName: string;
  readonly onClose: () => void;
}

export function InviteDialog({ orgId, orgName, onClose }: InviteDialogProps) {
  const domain = useOrgDomain();
  const [busy, setBusy] = useState(false);
  const [legacy, setLegacy] = useState(false);
  const [outcome, setOutcome] = useState<InviteOutcome | null>(null);
  const [result, setResult] = useState<InviteResult | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  const inFlight = useRef(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const submit = async () => {
    if (inFlight.current || outcome?.tone === 'warning') return;
    inFlight.current = true;
    setBusy(true);
    setOutcome(null);
    try {
      const reply = await domain.labelled('生成邀请链接').createInvite(orgId, !legacy);
      if (!alive.current) return;
      if (reply.kind === 'ok') setResult(reply.value);
      else if (reply.kind === 'failed') {
        setOutcome(reply.unknown
          ? { tone: 'warning', text: ORG_COPY.inviteUnknown }
          : { tone: 'danger', text: ORG_COPY.inviteFailed(reply.message) });
      }
    } catch {
      if (alive.current) setOutcome({ tone: 'warning', text: ORG_COPY.inviteUnknown });
    } finally {
      inFlight.current = false;
      if (alive.current) setBusy(false);
    }
  };

  if (result !== null) {
    return (
      <Dialog
        open
        title="邀请链接已生成"
        onClose={onClose}
        closeLabel="关闭"
        className="org-invite-dialog"
        actions={[
          { label: '关闭', onClick: onClose },
          {
            label: '复制链接',
            variant: 'primary',
            onClick: () => {
              void writeClipboard(result.link).then((ok) => {
                if (alive.current) setCopied(ok ? `${ORG_COPY.copied}邀请链接` : ORG_COPY.copyFailed);
              });
            },
          },
        ]}
      >
        <Notice tone="warning">{ORG_COPY.inviteSecretHint}</Notice>
        <dl className="org-invite-dialog__facts">
          <div>
            <dt>邀请链接</dt>
            <dd><code>{result.link}</code></dd>
          </div>
          <div>
            <dt>有效期</dt>
            <dd>{`${result.expiresAt} 到期`}</dd>
          </div>
        </dl>
        <p className="org-invite-dialog__copied" role="status" aria-live="polite">{copied}</p>
      </Dialog>
    );
  }

  const close = () => {
    if (!inFlight.current) onClose();
  };
  return (
    <Dialog
      open
      title={`邀请成员加入 ${orgName}`}
      description={ORG_COPY.inviteSecretHint}
      onClose={close}
      closeLabel="关闭"
      className="org-invite-dialog"
      actions={outcome?.tone === 'warning' ? [{ label: '关闭', onClick: close }] : [
        { label: '取消', disabled: busy, onClick: close },
        { label: '生成邀请链接', variant: 'primary', loading: busy, disabled: busy, onClick: () => void submit() },
      ]}
    >
      <Switch label={ORG_COPY.inviteLegacyChoice} checked={legacy} onChange={(next) => {
        setLegacy(next);
        setOutcome(null);
      }} disabled={busy || outcome?.tone === 'warning'} />
      <Notice tone={legacy ? 'warning' : 'info'}>{legacy ? ORG_COPY.inviteLegacy : ORG_COPY.inviteVerified}</Notice>
      {outcome ? <Notice tone={outcome.tone} role="alert">{outcome.text}</Notice> : null}
    </Dialog>
  );
}
