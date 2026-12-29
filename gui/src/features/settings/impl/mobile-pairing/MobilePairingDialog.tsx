/**
 * Decision record (#1478 phone pairing on the PC GUI, 2026-12-20; design PR #1480 as a temporary reference):
 * - One dialog, 「连接手机」, opened from the current device page and, since 2026-12-24, from the
 *   devices popover through the shell's `mobile-pairing` modal. Its overview shows 配对手机 (QR, the short code in two
 *   groups of four, a live countdown, then a greyed code with 重新生成 once expired) and the paired phones with 撤销.
 * - Confirmations replace the overview inside the same dialog instead of stacking a second modal: stacked dialogs
 *   share one Escape listener order and the outer one would close first.
 * - The intro code is shown only inside 「手机无法扫码？」 for the manual fallback; keys, targetHost and bindingId are
 *   never shown.
 */
import type { ReactNode } from 'react';
import { Button, Dialog, ListRow, Notice, type DialogAction } from '../../../../components/primitives';
import { QrCode } from '../../../../components/qr';
import type { MobilePairingApi, MobilePairingSession, MobilePhone } from '../api/mobile-pairing-api';
import { formatWhen } from '../shared/format';
import {
  useMobilePairingController,
  type MobilePairingActions,
  type MobilePairingModel,
} from './use-mobile-pairing-controller';
import './mobile-pairing.css';

export function groupShortCode(code: string): string {
  return code.length === 8 ? `${code.slice(0, 4)} ${code.slice(4)}` : code;
}

export function formatCountdown(ms: number): string {
  const seconds = Math.ceil(ms / 1000);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

function phoneName(name: string | null | undefined): string {
  return name && name.trim() ? name : '未命名的手机';
}

function SessionBlock({ session, model, actions }: { session: MobilePairingSession; model: MobilePairingModel; actions: MobilePairingActions }) {
  const expired = model.remainingMs <= 0;
  return (
    <div className="mobile-pairing__session" data-pairing-session={expired ? 'expired' : 'live'}>
      <QrCode value={session.pairingLink} label={expired ? '已过期的配对二维码' : '配对二维码'} dimmed={expired} />
      <div className="mobile-pairing__code">
        <span className="mobile-pairing__code-label">配对短码</span>
        <strong className="mobile-pairing__code-value" aria-label={`配对短码 ${session.shortCode}`}>{groupShortCode(session.shortCode)}</strong>
        {expired ? (
          <>
            <span role="status">二维码已过期</span>
            <Button variant="primary" onClick={actions.onCreate} loading={model.busy}>重新生成</Button>
          </>
        ) : (
          <span role="timer" aria-live="off">{`剩余 ${formatCountdown(model.remainingMs)}`}</span>
        )}
      </div>
      {!expired && (
        <p className="mobile-pairing__hint">在手机 mobe App 上点「扫码配对」，扫描这个二维码，然后在这里点「允许」。</p>
      )}
      {!expired && (
        <details className="mobile-pairing__manual">
          <summary>手机无法扫码？</summary>
          <p>在手机上展开「手动配对」，粘贴下面的引介码并导入，再输入上面的配对短码。</p>
          <textarea readOnly rows={3} aria-label="引介码" value={session.introCode} onFocus={(event) => event.currentTarget.select()} />
        </details>
      )}
    </div>
  );
}

function PhonesBlock({ model, actions }: { model: MobilePairingModel; actions: MobilePairingActions }) {
  const phones = model.status?.bindings ?? [];
  const active = phones.filter((phone) => phone.status === 'ACTIVE');
  const revoked = phones.length - active.length;
  return (
    <section className="mobile-pairing__phones" aria-label="已配对的手机">
      <h3>已配对的手机</h3>
      {model.statusError ? <Notice tone="warning" role="status">{model.statusError}</Notice> : null}
      {model.status && active.length === 0 ? <p>还没有配对的手机。</p> : null}
      {active.length > 0 ? (
        <ul className="device-list">
          {active.map((phone) => (
            <li key={phone.bindingId}>
              <ListRow
                title={phoneName(phone.installationName)}
                subtitle={`配对于 ${formatWhen(phone.createdAtMs, Date.now())}`}
                trailing={model.canRevoke ? <Button size="compact" variant="text" onClick={() => actions.onAskRevoke(phone)}>撤销</Button> : undefined}
              />
            </li>
          ))}
        </ul>
      ) : null}
      {revoked > 0 ? <p className="mobile-pairing__muted">{`另有 ${revoked} 台已撤销`}</p> : null}
    </section>
  );
}

function Overview({ model, actions }: { model: MobilePairingModel; actions: MobilePairingActions }) {
  const waiting = model.waitingPhone;
  const confirmedPending = model.status?.pending?.status === 'CONFIRMED';
  return (
    <div className="mobile-pairing">
      {model.allowedName !== null && confirmedPending ? (
        <Notice tone="info" role="status">{`已允许「${phoneName(model.allowedName)}」，等待手机完成连接…`}</Notice>
      ) : null}
      {model.rejectedName !== null && (
        <Notice tone="info" role="status">{`已拒绝「${phoneName(model.rejectedName)}」的配对请求。原二维码和短码已失效。`}</Notice>
      )}
      {waiting && model.canConfirm ? (
        <Notice tone="warning" role="status" action={{ label: '查看', onClick: actions.onReviewWaiting }}>
          {`「${phoneName(waiting.installationName)}」正在请求连接这台电脑`}
        </Notice>
      ) : null}
      {model.session ? (
        <SessionBlock session={model.session} model={model} actions={actions} />
      ) : (
        <div className="mobile-pairing__start">
          <p>在电脑上生成配对二维码，用手机上的 mobe App 扫码，再回到这里允许这台手机。二维码 5 分钟内有效。</p>
          <Button variant="primary" onClick={actions.onCreate} loading={model.busy}>
            {model.rejectedName === null ? '配对手机' : '重新生成'}
          </Button>
        </div>
      )}
      {model.error ? <Notice tone="danger" role="alert">{model.error}</Notice> : null}
      <PhonesBlock model={model} actions={actions} />
    </div>
  );
}

export interface MobilePairingDialogProps {
  readonly open: boolean;
  readonly api: MobilePairingApi | undefined;
  readonly onClose: () => void;
  readonly now?: () => number;
  readonly identity?: ReactNode;
}

export function MobilePairingDialog({ open, api, onClose, now, identity }: MobilePairingDialogProps) {
  const { model, actions } = useMobilePairingController(api, open, now);
  const stage = model.stage;
  if (stage.kind === 'allow') {
    const name = phoneName(stage.phone.installationName);
    const left = Math.max(0, stage.phone.expiresAtMs - (now ?? Date.now)());
    const buttons: DialogAction[] = [
      ...(model.canReject ? [{ label: '拒绝', onClick: actions.onReject, variant: 'danger' as const, disabled: model.busy }] : []),
      { label: '稍后决定', onClick: actions.onDecline, variant: 'secondary', disabled: model.busy },
      { label: '允许', onClick: actions.onAllow, variant: 'primary', loading: model.busy },
    ];
    return (
      <Dialog key={stage.phone.pairingId ?? stage.phone.clientPublic} open={open} title="允许手机连接？" onClose={onClose} actions={buttons} className="mobile-pairing-dialog">
        {identity}
        <p>{`允许「${name}」连接这台电脑？`}</p>
        {!model.canReject && <p className="mobile-pairing__muted">当前版本暂不支持拒绝。选择「稍后决定」后，请求到期才会失效。</p>}
        <p className="mobile-pairing__muted">{`允许后，这台手机可以查看和发送你在这台电脑上的对话。请求在 ${formatCountdown(left)} 后过期。`}</p>
        {model.error ? <Notice tone="danger" role="alert">{model.error}</Notice> : null}
      </Dialog>
    );
  }
  if (stage.kind === 'revoke') {
    const buttons: DialogAction[] = [
      { label: '取消', onClick: actions.onCancelRevoke, variant: 'secondary', disabled: model.busy },
      { label: '撤销', onClick: actions.onConfirmRevoke, variant: 'danger', loading: model.busy },
    ];
    return (
      <Dialog open={open} title="撤销手机" onClose={actions.onCancelRevoke} actions={buttons} className="mobile-pairing-dialog">
        <p>{`撤销后「${phoneName(stage.phone.installationName)}」立即不能再连接这台电脑，需要重新配对才能使用。`}</p>
        {model.error ? <Notice tone="danger" role="alert">{model.error}</Notice> : null}
      </Dialog>
    );
  }
  return (
    <Dialog open={open} title="连接手机" onClose={onClose} className="mobile-pairing-dialog"
      actions={[{ label: '完成', onClick: onClose, variant: 'secondary' }]}>
      {identity}
      <Overview model={model} actions={actions} />
    </Dialog>
  );
}

export type { MobilePhone };
