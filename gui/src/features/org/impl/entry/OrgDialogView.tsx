/*
 * Decision record (GUI rework P3 layer A, 2026-12-09; P3-plan §1.1):
 * - The join-or-create dialog is the shell's `org-dialog` modal; the shell only hosts it, so the content brings
 *   its own `Dialog`. Closing returns focus through the dialog primitive.
 * - Tabs 「创建」「加入」 are drawn only for the modes the catalogue allows; with one mode there is no tab list.
 * - The create field's placeholder follows the name rule (lower case); the join field shows the real invite
 *   forms without a scheme (the request-path gate forbids URL literals in `gui/src`). Field errors are shown in
 *   place and the submit button stays pressable.
 * - Join progress shows the four `ORG_COPY.joinSteps`. An unknown result hides the progress. The address-request
 *   flow offers an explicit recheck; a known failure shows its reason and next step.
 * - A link held since before sign-in is already in memory, so on the join tab the dialog never shows the invitation
 *   field while it is held: the account consent notice (「当前账号 <账号>。」) and one 「加入组织」 wait for the
 *   click, and while the join runs the dialog names the account it runs with. Neither appears until the account
 *   has a name, as with every join. Once the join has failed only its reason is shown. The other tabs are as
 *   without a held link, so the user can still create or request; the link waits for the join tab.
 */
import { useEffect, useId, useRef } from 'react';
import {
  Button,
  Dialog,
  Field,
  Notice,
  Stepper,
  Tabs,
  type StepDefinition,
  type StepStatus,
} from '../../../../components/primitives';
import { ORG_COPY } from '../domain/copy';
import type { JoinStep } from '../domain/types';
import { useOrgDialog, type HeldInvitation, type OrgDialogController, type OrgDialogMode, type OrgEntryShell } from './use-org-entry-controller';
import './org-entry.css';

const JOIN_STEPS: readonly JoinStep[] = ['connect', 'join', 'register', 'peers'];

const MODE_LABELS: Readonly<Record<OrgDialogMode, string>> = { create: '创建', join: ORG_COPY.joinByLink, request: ORG_COPY.requestJoin };

function joinSteps(progress: OrgDialogController['progress']): readonly StepDefinition[] {
  const at = progress && 'step' in progress ? JOIN_STEPS.indexOf(progress.step) : -1;
  return JOIN_STEPS.map((step, index) => {
    let status: StepStatus = progress?.kind === 'completed' ? 'completed' : 'pending';
    if (progress?.kind === 'running') status = index <= at ? 'completed' : 'pending';
    if (progress?.kind === 'failed') status = index < at ? 'completed' : index === at ? 'failed' : 'pending';
    return { id: step, label: ORG_COPY.joinSteps[index], status };
  });
}

export function OrgDialogView({ controller }: { readonly controller: OrgDialogController }) {
  const { modes, mode, draft, fieldError, busy, progress, outcome, pending, requestUnknown, cooldown, joined,
    onMode, onDraft, onSubmit, onRecheck, onClose, preview, onConfirm, checking, checkUnavailable,
    verifiedInvite, joinSlowWait, inviteWaiting, inviteWaitText, onStopWaiting, confirmAccount, onConfirmAccount, accountName, held } = controller;
  const title = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (preview) title.current?.focus();
  }, [preview]);
  const fieldId = useId();
  const inviteHintId = useId();
  if (modes.length === 0) return null;
  const create = mode === 'create';
  const request = mode === 'request';
  const requestUnavailable = request && (!accountName || !controller.deviceReady || controller.membershipConflict);
  const current = progress && 'step' in progress ? progress.step : '';
  const waiting = (pending?.remaining ?? 0) > 0;
  const existing = request ? controller.existingMembership : null;
  const asking = confirmAccount !== null && !busy && joined === null;
  const deviceUnavailable = mode === 'join' && !controller.deviceReady;
  const heldJoining = held && mode === 'join' && !asking && joined === null;
  const fieldLabel = create ? '组织名称' : request ? ORG_COPY.orgAddressLabel : '邀请码或邀请链接';
  const placeholder = create ? '例如 acme' : request ? 'mobe-org:v2:…' : '粘贴一次性邀请链接或邀请码';
  const submitLabel = create ? ORG_COPY.createButton : request ? ORG_COPY.requestJoin : verifiedInvite ? ORG_COPY.joinOrg : '核对组织';
  return (
    <Dialog
      open
      title="加入或创建组织"
      description="组织是一个共享的 OrgFS 空间。之后会按空间里可达的范围筛选 Agent 和联系人。"
      onClose={onClose}
      closeLabel="关闭"
      className="org-dialog"
    >
      {modes.length > 1 ? (
        <Tabs
          label="加入或创建"
          value={mode}
          items={modes.map((id) => ({ id, label: MODE_LABELS[id] }))}
          onChange={onMode}
        />
      ) : null}
      <form
        className="org-dialog__form"
        data-org-request-form={request ? '' : undefined}
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          onSubmit();
        }}
      >
        {joined && !request || asking || heldJoining ? null : (
          <Field label={fieldLabel} htmlFor={fieldId} error={fieldError ?? undefined}>
            <input
              id={fieldId}
              className="org-dialog__input"
              autoComplete="off"
              spellCheck={false}
              placeholder={placeholder}
              type={mode === 'join' ? 'password' : 'text'}
              value={draft}
              disabled={busy || joined !== null}
              onChange={(event) => onDraft(event.target.value)}
            />
          </Field>
        )}
        {request && !joined ? (
          <div className="org-dialog__preview" id={inviteHintId}>
            {accountName ? <span>当前账号 <bdi>{accountName}</bdi></span> : <span>无法核对当前账号，请检查登录状态。</span>}
            {!controller.deviceReady && <span>当前设备状态未确认，请检查设备状态后重试。</span>}
            {controller.requestOrgId && (
              <span>地址中的组织标识尚未核验，请与组织所有者核对。<br /><bdi dir="ltr">{controller.requestOrgId}</bdi></span>
            )}
          </div>
        ) : null}
        {heldJoining && busy ? <Notice><span id={inviteHintId}>已登录为 <bdi>{accountName}</bdi>，正在用此账号加入组织。</span></Notice> : null}
        {asking || (verifiedInvite || deviceUnavailable) && !joined && !(heldJoining && busy) ? <Notice><span id={inviteHintId}>
          {accountName ? <>当前账号 <bdi>{accountName}</bdi>。</> : null}
          {deviceUnavailable && '当前设备状态未确认，请检查设备状态后重试。'}
          {(asking || verifiedInvite) && ORG_COPY.inviteProofSharing}
        </span></Notice> : null}
        {asking ? (
          <Button type="button" variant="primary" aria-describedby={inviteHintId} onClick={onConfirmAccount} disabled={!controller.deviceReady}>
            {ORG_COPY.joinOrg}
          </Button>
        ) : preview ? (
          <div className="org-dialog__preview">
            <h3 ref={title} tabIndex={-1}>
              核对组织 <bdi>{preview.name}</bdi>
              <span>当前账号 <bdi>{controller.accountName}</bdi></span>
              <span>目录 ID <bdi dir="ltr">{preview.spaceId}</bdi></span>
            </h3>
            {controller.deviceOnly ? (
              <Notice tone="warning">
                <span id={inviteHintId}>
                  这条邀请只登记设备，不核验账号。需要私聊时，请先取消，向组织所有者索取账号核验邀请。
                  {modes.includes('request') ? '若组织已开放申请，也可以用组织地址「申请加入」。' : null}
                </span>
              </Notice>
            ) : null}
            <Button
              type="button"
              variant="primary"
              disabled={busy || deviceUnavailable}
              aria-describedby={controller.deviceOnly ? inviteHintId : undefined}
              onClick={onConfirm}
            >
              确认加入
            </Button>
          </div>
        ) : joined ? (
          <>
            {controller.inviteReview ? (
              <>
                <Notice tone="warning" role="status">{controller.inviteReview}</Notice>
                {deviceUnavailable ? null : (
                  <Button type="button" variant="secondary" disabled={!controller.verifyInvite} onClick={controller.verifyInvite}>
                    核实成员资格
                  </Button>
                )}
              </>
            ) : !request ? (
              <Notice tone="positive" role="status">
                {joined.namePending ? '已加入组织，名称同步中' : ORG_COPY.joined(joined.name)}
              </Notice>
            ) : null}
            {!request && !controller.inviteReview && joined.namePending ? (
              <Button type="button" variant="secondary" disabled={checking} onClick={onRecheck}>重新读取组织名称</Button>
            ) : null}
            <Button type="button" variant="primary" disabled={!!controller.inviteReview} onClick={onClose}>完成</Button>
          </>
        ) : inviteWaiting ? (
          <Button type="button" variant="secondary" onClick={onStopWaiting}>停止等待</Button>
        ) : !heldJoining && !checkUnavailable && !requestUnknown && (request || !pending) ? (
          <Button type="submit" variant="primary" loading={busy || checking}
            aria-describedby={verifiedInvite || deviceUnavailable || request ? inviteHintId : undefined}
            disabled={requestUnavailable || existing !== null || waiting || cooldown > 0 || checking || deviceUnavailable}>
            {submitLabel}
          </Button>
        ) : null}
        {mode === 'join' && !busy && !joined ? (
          <Button type="button" variant="secondary" onClick={onClose}>取消</Button>
        ) : null}
      </form>
      {inviteWaiting ? <Notice role="status">{inviteWaitText}</Notice> : null}
      {joinSlowWait ? <Notice role="status">{ORG_COPY.joinWaitingOwner}</Notice> : null}
      {request && busy ? <Notice>{ORG_COPY.requestJoining}</Notice> : null}
      {!create && progress ? (
        <Stepper steps={joinSteps(progress)} currentId={current} ariaLabel="加入进度" />
      ) : null}
      {request && joined ? <Notice tone="positive" role="status">{ORG_COPY.joined(joined.name)}</Notice> : null}
      {controller.membershipConflict ? (
        <Notice role="status" tone="warning">本机组织列表与成员资格记录不一致。请重新核对组织名册后再申请。</Notice>
      ) : existing !== null ? (
        <Notice role="status">本机组织列表显示你已加入「<bdi>{existing}</bdi>」，无需重复申请。</Notice>
      ) : pending || outcome ? (
        <div className={pending || requestUnknown ? 'org-dialog__outcome org-dialog__pending' : 'org-dialog__outcome'}>
          {pending ? (
            <Notice tone="warning" role="status" title={request ? ORG_COPY.requestPendingTitle : ORG_COPY.inviteWait}>
              {waiting ? `请等待 ${Math.ceil(pending.remaining / 1000)} 秒后再查询。` : '现在可以再次查询。'}
              {pending.requestId ? <p>申请编号：{pending.requestId}</p> : null}
            </Notice>
          ) : null}
          {outcome ? (
            <Notice tone={outcome.tone === 'unknown' ? 'warning' : 'danger'} role={requestUnknown ? 'status' : 'alert'}>
              <span className="org-dialog__reason">{outcome.text}</span>
              {cooldown > 0 ? (
                <span className="org-dialog__next">请等待 {Math.ceil(cooldown / 1000)} 秒后再试。</span>
              ) : outcome.next ? <span className="org-dialog__next">{outcome.next}</span> : null}
            </Notice>
          ) : null}
          {outcome?.reviewMembership ? (
            <Button type="button" variant="secondary" disabled={busy || checking} onClick={onRecheck}>
              核对组织列表
            </Button>
          ) : null}
          {pending || requestUnknown ? (
            <Button type="button" variant="secondary" disabled={requestUnavailable || waiting || busy || checking || cooldown > 0} onClick={onRecheck}>
              {ORG_COPY.resumeRequest}
            </Button>
          ) : null}
        </div>
      ) : null}
    </Dialog>
  );
}

/** The `org-dialog` modal wired to the shell. */
export function OrgDialogScreen({ shell, accountName, accountOwner, deviceReady, initialMode, held }: {
  readonly shell: OrgEntryShell;
  readonly accountName: string | null;
  readonly accountOwner: string | null;
  readonly deviceReady: boolean;
  readonly initialMode?: OrgDialogMode;
  readonly held?: HeldInvitation;
}) {
  return <OrgDialogView controller={useOrgDialog(shell, accountName, deviceReady, initialMode, held, accountOwner)} />;
}
