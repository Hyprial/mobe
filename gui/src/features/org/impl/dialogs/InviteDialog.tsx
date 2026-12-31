/*
 * Decision record (GUI organisation invitations, 2026-12-09):
 * - Overview and manage share one recipient-free form for account-verified links.
 * - The link is a credential. Keep it in the active view and copy it only on request.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Button, Card, Dialog, Notice } from '../../../../components/primitives';
import { useOrgDomain } from '../domain/context';
import { canConfirmRosterChange } from '../domain/roster/confirmation';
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

function useInviteIssuer(orgId: string) {
  const domain = useOrgDomain();
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<InviteOutcome | null>(null);
  const [result, setResult] = useState<InviteResult | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  const inFlight = useRef(false);
  const generation = useRef(0);

  const clear = useCallback(() => {
    generation.current++;
    inFlight.current = false;
    setBusy(false);
    setOutcome(null);
    setResult(null);
    setCopied(null);
  }, []);

  useLayoutEffect(() => {
    clear();
    return () => { generation.current++; };
  }, [clear, domain.gateway, orgId]);

  const expire = useCallback(() => {
    clear();
    setOutcome({ tone: 'danger', text: '邀请链接已过期，请重新生成。' });
  }, [clear]);

  useEffect(() => {
    if (!result) return;
    const current = generation.current;
    let timer: ReturnType<typeof setTimeout>;
    const check = () => {
      if (current !== generation.current) return;
      const remaining = result.expiresAtMs - Date.now();
      if (remaining <= 0) expire();
      else timer = setTimeout(check, Math.min(remaining, 2_147_483_647));
    };
    check();
    return () => clearTimeout(timer);
  }, [result, expire]);

  const ready = domain.snapshot.status === 'ready';

  const submit = async () => {
    if (!ready || domain.currentSnapshot().status !== 'ready') return;
    if (inFlight.current || result || outcome?.tone === 'warning') return;
    const current = generation.current;
    inFlight.current = true;
    setBusy(true);
    setOutcome(null);
    try {
      const gateway = domain.labelled('生成邀请链接');
      const read = await gateway.refresh(orgId);
      if (current !== generation.current) return;
      if (read.kind !== 'ok' || !canConfirmRosterChange(domain.snapshot, domain.currentSnapshot(), orgId)) {
        setOutcome({ tone: 'danger', text: '未能确认当前组织的邀请权限。请重新读取名册后再试。' });
        return;
      }
      const reply = await gateway.createInvite(orgId, true);
      if (current !== generation.current) return;
      if (reply.kind === 'ok') {
        if (reply.value.expiresAtMs <= Date.now()) expire();
        else setResult(reply.value);
      } else if (reply.kind === 'failed') {
        setOutcome(reply.unknown
          ? { tone: 'warning', text: ORG_COPY.inviteUnknown }
          : { tone: 'danger', text: ORG_COPY.inviteFailed(reply.message, reply.code) });
      }
    } catch {
      if (current === generation.current) setOutcome({ tone: 'warning', text: ORG_COPY.inviteUnknown });
    } finally {
      if (current === generation.current) {
        inFlight.current = false;
        setBusy(false);
      }
    }
  };

  const copy = async () => {
    if (!result) return;
    if (result.expiresAtMs <= Date.now()) return expire();
    const current = generation.current;
    const ok = await writeClipboard(result.link);
    if (current === generation.current) setCopied(ok ? `${ORG_COPY.copied}邀请链接` : ORG_COPY.copyFailed);
  };

  return { ready, busy, result, outcome, copied, submit, copy, clear };
}

function InviteFacts({ result, copied }: { result: InviteResult; copied: string | null }) {
  return (
    <>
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
    </>
  );
}

function InviteInfo({ outcome }: { outcome: InviteOutcome | null }) {
  return (
    <>
      <Notice tone="info">{ORG_COPY.inviteVerified}</Notice>
      {outcome ? <Notice tone={outcome.tone} role="alert">{outcome.text}</Notice> : null}
    </>
  );
}

export function InviteCard({ orgId, orgName }: Omit<InviteDialogProps, 'onClose'>) {
  const { ready, busy, result, outcome, copied, submit, copy, clear } = useInviteIssuer(orgId);
  const title = `邀请成员加入 ${orgName}`;
  return (
    <Card as="section" className="org-invite-card" aria-label={title}>
      <h3 className="org-invite-card__title">{title}</h3>
      {result ? (
        <div role="group" aria-label="邀请链接已生成">
          <InviteFacts result={result} copied={copied} />
          <div className="org-overview__actions">
            <Button variant="secondary" onClick={clear}>关闭</Button>
            <Button variant="primary" onClick={() => void copy()}>复制链接</Button>
          </div>
        </div>
      ) : (
        <>
          <p className="org-overview__hint">单人邀请链接只能使用一次，请私发给受邀人。对方需要 mobe 0.5.7 或更新版本。</p>
          <InviteInfo outcome={outcome} />
          <div className="org-overview__actions">
            {outcome?.tone === 'warning' ? (
              <Button variant="secondary" onClick={clear}>关闭</Button>
            ) : (
              <Button variant="primary" loading={busy} disabled={!ready || busy} onClick={() => void submit()}>生成邀请链接</Button>
            )}
          </div>
        </>
      )}
    </Card>
  );
}

export function InviteDialog({ orgId, orgName, onClose, paused }: InviteDialogProps & { readonly paused: boolean }) {
  const { ready, busy, result, outcome, copied, submit, copy } = useInviteIssuer(orgId);
  if (paused) return null;
  const close = () => {
    if (!busy) onClose();
  };
  if (result) {
    return (
      <Dialog
        open
        title="邀请链接已生成"
        onClose={onClose}
        closeLabel="关闭"
        className="org-invite-dialog"
        actions={[
          { label: '关闭', onClick: onClose },
          { label: '复制链接', variant: 'primary', onClick: () => void copy() },
        ]}
      >
        <InviteFacts result={result} copied={copied} />
      </Dialog>
    );
  }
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
        { label: '生成邀请链接', variant: 'primary', loading: busy, disabled: !ready || busy, onClick: () => void submit() },
      ]}
    >
      <InviteInfo outcome={outcome} />
    </Dialog>
  );
}
