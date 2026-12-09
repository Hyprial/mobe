/*
 * Decision record (GUI rework P3 layer A, 2026-12-09; P3-plan §1.1):
 * - The join-or-create dialog is the shell's `org-dialog` modal; the shell only hosts it, so the content brings
 *   its own `Dialog`. Closing returns focus through the dialog primitive.
 * - Tabs 「创建」「加入」 are drawn only for the modes the catalogue allows; with one mode there is no tab list.
 * - The create field's placeholder follows the name rule (lower case); the join field shows the real invite
 *   forms without a scheme (the request-path gate forbids URL literals in `gui/src`). Field errors are shown in
 *   place and the submit button stays pressable.
 * - Join progress shows the four `ORG_COPY.joinSteps`; an unknown result hides the progress and shows only the
 *   unknown-result text, a known failure shows its reason and next step.
 */
import { useId } from 'react';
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
import { useOrgDialog, type OrgDialogController, type OrgDialogMode, type OrgEntryShell } from './use-org-entry-controller';
import './org-entry.css';

const JOIN_STEPS: readonly JoinStep[] = ['connect', 'join', 'register', 'peers'];

const MODE_LABELS: Readonly<Record<OrgDialogMode, string>> = { create: '创建', join: '加入' };

function joinSteps(progress: OrgDialogController['progress']): readonly StepDefinition[] {
  const at = progress && progress.kind !== 'pending' ? JOIN_STEPS.indexOf(progress.step) : -1;
  return JOIN_STEPS.map((step, index) => {
    let status: StepStatus = 'pending';
    if (progress?.kind === 'running') status = index <= at ? 'completed' : 'pending';
    if (progress?.kind === 'failed') status = index < at ? 'completed' : index === at ? 'failed' : 'pending';
    return { id: step, label: ORG_COPY.joinSteps[index], status };
  });
}

export function OrgDialogView({ controller }: { readonly controller: OrgDialogController }) {
  const { modes, mode, draft, fieldError, busy, progress, outcome, onMode, onDraft, onSubmit, onClose } = controller;
  const fieldId = useId();
  if (modes.length === 0) return null;
  const create = mode === 'create';
  const current = progress && progress.kind !== 'pending' ? progress.step : '';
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
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          onSubmit();
        }}
      >
        <Field label={create ? '组织名称' : '邀请码或邀请链接'} htmlFor={fieldId} error={fieldError ?? undefined}>
          <input
            id={fieldId}
            className="org-dialog__input"
            autoComplete="off"
            spellCheck={false}
            placeholder={create ? '例如 acme' : '邀请链接 …/join#v2.… 或邀请码 mobe-invite:v2:…'}
            value={draft}
            disabled={busy}
            onChange={(event) => onDraft(event.target.value)}
          />
        </Field>
        <Button type="submit" variant="primary" loading={busy}>
          {create ? '创建组织' : '加入组织'}
        </Button>
      </form>
      {!create && progress ? (
        <Stepper steps={joinSteps(progress)} currentId={current} ariaLabel="加入进度" />
      ) : null}
      {outcome ? (
        <Notice tone={outcome.tone === 'unknown' ? 'warning' : 'danger'} role="alert">
          <span className="org-dialog__reason">{outcome.text}</span>
          {outcome.next ? <span className="org-dialog__next">{outcome.next}</span> : null}
        </Notice>
      ) : null}
    </Dialog>
  );
}

/** The `org-dialog` modal wired to the shell. */
export function OrgDialogScreen({ shell }: { readonly shell: OrgEntryShell }) {
  return <OrgDialogView controller={useOrgDialog(shell)} />;
}
