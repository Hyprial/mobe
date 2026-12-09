/*
 * Decision record (GUI rework P3 layer B, 2026-12-09; P3-plan §1.3 邀请, owner #22):
 * - Until the org-cell line's UID invitations land, `org.invite` needs `user`, so the dialog asks for the other
 *   person's account first and passes it trimmed, as the old invite form did. The field goes when `user` becomes
 *   optional.
 * - An invitation link is a credential: it lives only in this dialog's state and the clipboard the user asks for.
 *   It is never put in a URL, storage or a log, and it is gone when the dialog closes.
 * - The short link is shown first when the daemon gives one; 复制链接 copies it, or the full link otherwise. The
 *   expiry reads 1 小时内有效（hh:mm 前）. A failed or unknown result keeps the account so the user can retry; an
 *   unknown result says the request may have gone out and does not retry by itself.
 * - Used by the overview invites tab and, in layer C, by the manage roster; one dialog, no copies.
 * - The write goes through the gateway labelled 生成邀请链接, so an unavailable result is one toast naming it.
 */
import { useEffect, useId, useRef, useState } from 'react';
import { Dialog, Field, Notice } from '../../../../components/primitives';
import { useOrgDomain } from '../domain/context';
import { ORG_COPY } from '../domain/copy';
import type { InviteResult } from '../domain/types';
import { validateAccount } from '../domain/validation';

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
  const fieldId = useId();
  const [account, setAccount] = useState('');
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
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
    if (inFlight.current) return;
    const invalid = validateAccount(account);
    setFieldError(invalid);
    if (invalid) return;
    inFlight.current = true;
    setBusy(true);
    setOutcome(null);
    try {
      const reply = await domain.labelled('生成邀请链接').createInvite(orgId, account.trim());
      if (!alive.current) return;
      if (reply.kind === 'ok') setResult(reply.value);
      else if (reply.kind === 'failed') {
        setOutcome(reply.unknown
          ? { tone: 'warning', text: reply.message }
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
    const preferred = result.shortLink ?? result.link;
    return (
      <Dialog
        open
        title="邀请链接已生成"
        description={ORG_COPY.inviteGenerated}
        onClose={onClose}
        closeLabel="关闭"
        className="org-invite-dialog"
        actions={[
          { label: '关闭', onClick: onClose },
          {
            label: '复制链接',
            variant: 'primary',
            onClick: () => {
              void writeClipboard(preferred).then((ok) => {
                if (alive.current) setCopied(ok ? `${ORG_COPY.copied}邀请链接` : ORG_COPY.copyFailed);
              });
            },
          },
        ]}
      >
        <Notice tone="warning">{ORG_COPY.inviteSecretHint}</Notice>
        <dl className="org-invite-dialog__facts">
          {result.shortLink ? (
            <div>
              <dt>短链接</dt>
              <dd><code>{result.shortLink}</code></dd>
            </div>
          ) : null}
          <div>
            <dt>邀请链接</dt>
            <dd><code>{result.link}</code></dd>
          </div>
          <div>
            <dt>有效期</dt>
            <dd>{`1 小时内有效（${result.expiresAt} 前）`}</dd>
          </div>
        </dl>
        <p className="org-invite-dialog__copied" role="status" aria-live="polite">{copied}</p>
      </Dialog>
    );
  }

  return (
    <Dialog
      open
      title={`邀请成员加入 ${orgName}`}
      description="生成一次性邀请链接，私发给对方。"
      onClose={onClose}
      closeLabel="关闭"
      className="org-invite-dialog"
      actions={[
        { label: '取消', onClick: onClose },
        { label: '生成邀请链接', variant: 'primary', loading: busy, disabled: busy, onClick: () => void submit() },
      ]}
    >
      <Field label="对方账号" htmlFor={fieldId} hint="对方的 mobe 账号，例如 user:alice" error={fieldError ?? undefined} required>
        <input
          id={fieldId}
          className="org-invite-dialog__input"
          value={account}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => {
            setAccount(event.target.value);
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
      {outcome ? <Notice tone={outcome.tone} role="alert">{outcome.text}</Notice> : null}
    </Dialog>
  );
}
