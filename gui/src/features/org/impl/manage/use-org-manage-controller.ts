/*
 * Decision record (GUI rework P3 layer C, 2026-12-09; P3-plan §1.4, §2.2, F v3 §9.1):
 * - The viewed organisation and its detail come from the same loader as the overview (`useViewedOrgDetail`): the
 *   route's `orgId`, else the shell's current organisation. The tab lives in the route; the open sheet and dialog
 *   are page state and close when the page goes.
 * - Write entries are functions only when the viewer owns the organisation and the method catalog offers the
 *   methods (`refusal(...) === null`); otherwise they are `undefined` and the view draws nothing for them.
 * - Back goes to this organisation's overview (where 编辑组织 came from) with 返回组织, as F v3 §9.1 asks of a
 *   sub-page.
 * - A deleted sub-organisation that the shell was showing as current is cleared (`setCurrentOrgId(null)`), so the
 *   shell falls back to the daemon's current organisation. Success messages are shell toasts.
 * - Avatars come from the shared loader through the route's ports; no `avatar.*` request is made here.
 */
import { useEffect, useRef, useState } from 'react';
import { useAvatars, type AvatarKey, type AvatarPorts, type ResolvedAvatar } from '../../../avatar';
import { useOrgDomain } from '../domain/context';
import { membershipRevoked } from '../domain/roster/access';
import { copyOrgInvitation } from '../org-copy';
import type { OrgDetail, OrgSummary } from '../domain/types';
import { ORG_COPY } from '../domain/copy';
import { validateOrgName } from '../domain/validation';
import type { OrgEntryShell } from '../entry/use-org-entry-controller';
import { personAvatarKey, useViewedOrgDetail } from '../overview/use-org-overview-controller';
import type { PersonRow } from '../overview/org-overview-view-model';
import type { OrgManageTab } from '../../../../state/routes';
import { orgManageModel, type OrgManageModel, type OrgManageSheet } from './org-manage-view-model';

export interface OrgManageRoute {
  readonly orgId?: string;
  readonly tab?: OrgManageTab;
}

export type OrgManageDialog =
  | { readonly kind: 'invite'; readonly orgId: string; readonly scope: OrgDetail['rosterScope'] }
  | { readonly kind: 'remove'; readonly orgId: string; readonly scope: OrgDetail['rosterScope']; readonly person: PersonRow }
  | { readonly kind: 'new-sub-org' }
  | { readonly kind: 'delete'; readonly orgId: string; readonly orgName: string; readonly target: 'org' | 'sub-org' };

export interface OrgRenameState {
  readonly editing: boolean;
  readonly draft: string;
  readonly busy: boolean;
  readonly fieldError: string | null;
  readonly outcome: { readonly tone: 'danger' | 'warning'; readonly text: string } | null;
}

const CLOSED_RENAME: OrgRenameState = {
  editing: false,
  draft: '',
  busy: false,
  fieldError: null,
  outcome: null,
};

export interface AgentAccess {
  readonly owner: string;
  readonly createAgent: boolean;
}

export interface OrgManageController {
  readonly agentAccess?: AgentAccess;
  readonly checking: boolean;
  readonly currentOrgId: string | null;
  readonly onCreateAgent?: () => void;
  readonly model: OrgManageModel;
  readonly rename: OrgRenameState;
  readonly avatars: ReadonlyMap<AvatarKey, ResolvedAvatar>;
  readonly dialog: OrgManageDialog | null;
  readonly onTab: (tab: OrgManageTab) => void;
  readonly onOpenMember: (personId: string) => void;
  readonly onOpenSubOrg: (orgId: string) => void;
  readonly onCloseSheet: () => void;
  readonly onInvite?: () => void;
  readonly onRemoveMember?: (person: PersonRow) => void;
  readonly onNewSubOrg?: () => void;
  readonly onRenameStart?: () => void;
  readonly onRenameDraft: (text: string) => void;
  readonly onRenameCancel: () => void;
  readonly onRenameSave?: () => void;
  readonly onCopySpaceId?: () => void;
  readonly onDeleteOrg?: () => void;
  readonly onDeleteSubOrg?: (orgId: string, orgName: string) => void;
  readonly onCloseDialog: () => void;
  readonly onRemovalSubmitted: (text: string) => void;
  readonly onSubOrgCreated: (org: OrgSummary) => void;
  readonly onOrgDeleted: (deletion: Extract<OrgManageDialog, { kind: 'delete' }>) => void;
  readonly onBack?: () => void;
  readonly onRetry: () => void;
}

export function useOrgManage(
  shell: OrgEntryShell,
  route: OrgManageRoute,
  avatarPorts: AvatarPorts | undefined,
  agentAccess?: AgentAccess,
): OrgManageController {
  const domain = useOrgDomain();
  const { viewedId, detailError, retry, checking } = useViewedOrgDetail(shell, route.orgId, route.tab ?? 'basics');
  const revoked = !!viewedId && membershipRevoked(domain.snapshot.details[viewedId]);
  const [sheet, setSheet] = useState<OrgManageSheet | null>(null);
  const [dialog, setDialog] = useState<OrgManageDialog | null>(null);
  const [rename, setRename] = useState<OrgRenameState>(CLOSED_RENAME);
  const renameAttempt = useRef<symbol | null>(null);
  useEffect(() => {
    renameAttempt.current = null;
    setRename(CLOSED_RENAME);
  }, [viewedId, revoked]);

  const model = orgManageModel({
    checking,
    snapshot: domain.snapshot,
    viewedId,
    requestedTab: route.tab,
    detailError,
    sheet,
    offers: {
      agents: Boolean(agentAccess && domain.managedAgents),
      invite: domain.refusal('createInvite') === null,
      rename: domain.gateway.renameOrg !== undefined && domain.refusal('renameOrg') === null,
      remove: domain.refusal('previewRemoveMember') === null && domain.refusal('removeMember') === null,
      createSubOrg: domain.refusal('createOrg') === null,
      deleteOrg: domain.refusal('previewDelete') === null && domain.refusal('deleteOrg') === null,
    },
  });
  const avatars = useAvatars(avatarPorts, (model.roster ?? []).map((person) => personAvatarKey(person.owner)));
  const org = model.org;
  const scope = viewedId ? domain.snapshot.details[viewedId]?.rosterScope : undefined;
  const rosterDialog = dialog?.kind === 'invite' || dialog?.kind === 'remove' ? dialog : null;
  const childDelete = dialog?.kind === 'delete' && dialog.target === 'sub-org' ? dialog : null;
  const canKeepDelete = !childDelete || (model.subOrg?.deletable === true
    && model.subOrg.id === childDelete.orgId && model.subOrg.name === childDelete.orgName);
  const canKeepDialog = !revoked && canKeepDelete && (!rosterDialog || (rosterDialog.orgId === viewedId && rosterDialog.scope === scope
    && (rosterDialog.kind === 'invite' ? checking || model.canInvite : org?.owner && !model.rosterIssue && !model.error)));
  useEffect(() => {
    if (!canKeepDialog) setDialog(null);
    if (revoked || (sheet?.kind === 'member' && !model.member)) setSheet(null);
  }, [canKeepDialog, sheet, model.member, revoked]);
  const pinned = route.orgId === undefined ? {} : { orgId: route.orgId };

  const saveRename = async () => {
    const renameOrg = domain.labelled('保存组织名称').renameOrg;
    if (!org || !model.canRename || !renameOrg || rename.busy) return;
    const fieldError = validateOrgName(rename.draft);
    if (fieldError !== null) {
      setRename((current) => ({ ...current, fieldError, outcome: null }));
      return;
    }
    const attempt = Symbol();
    renameAttempt.current = attempt;
    const name = rename.draft.trim();
    setRename((current) => ({ ...current, busy: true, fieldError: null, outcome: null }));
    try {
      const result = await renameOrg(org.id, name);
      if (renameAttempt.current !== attempt) return;
      if (result.kind === 'ok') {
        renameAttempt.current = null;
        setRename(CLOSED_RENAME);
        shell.toast(`已将组织名称保存为 ${result.value.name}`);
        return;
      }
      setRename((current) => ({
        ...current,
        busy: false,
        outcome: result.kind === 'failed'
          ? { tone: result.unknown ? 'warning' : 'danger', text: result.message }
          : null,
      }));
    } catch {
      if (renameAttempt.current !== attempt) return;
      setRename((current) => ({
        ...current,
        busy: false,
        outcome: { tone: 'warning', text: ORG_COPY.renameUnknown },
      }));
    }
  };

  return {
    model,
    agentAccess,
    checking,
    currentOrgId: shell.currentOrgId,
    onCreateAgent: agentAccess?.createAgent && org?.spaceId ? () => shell.navigate({
      page: 'agent-create', directory: { id: org.id, spaceId: org.spaceId!, owner: agentAccess.owner },
    }) : undefined,
    rename,
    avatars,
    dialog: canKeepDialog && (!checking || dialog?.kind === 'invite') ? dialog : null,
    onTab: (tab) => {
      setSheet(null);
      shell.navigate({ page: 'org-manage', ...pinned, tab });
    },
    onOpenMember: (personId) => setSheet({ kind: 'member', personId }),
    onOpenSubOrg: (orgId) => setSheet({ kind: 'sub-org', orgId }),
    onCloseSheet: () => setSheet(null),
    onInvite: model.canInvite && org ? () => setDialog({ kind: 'invite', orgId: org.id, scope }) : undefined,
    onRemoveMember: model.member?.removable && org ? (person) => setDialog({ kind: 'remove', person, orgId: org.id, scope }) : undefined,
    onNewSubOrg: model.canCreateSubOrg ? () => setDialog({ kind: 'new-sub-org' }) : undefined,
    onRenameStart: model.canRename && org ? () => {
      renameAttempt.current = null;
      setRename({ ...CLOSED_RENAME, editing: true, draft: org.name });
    } : undefined,
    onRenameDraft: (text) => setRename((current) => ({
      ...current,
      draft: text,
      fieldError: null,
      outcome: null,
    })),
    onRenameCancel: () => {
      if (rename.busy) return;
      renameAttempt.current = null;
      setRename(CLOSED_RENAME);
    },
    onRenameSave: model.canRename && org ? () => void saveRename() : undefined,
    onCopySpaceId: org?.spaceId ? () => {
      const spaceId = org.spaceId!;
      void Promise.resolve(copyOrgInvitation()('code', spaceId)).then((copied) => {
        shell.toast(copied ? '已复制空间 ID' : '空间 ID 复制失败，请检查浏览器剪贴板权限。');
      });
    } : undefined,
    onDeleteOrg: model.canDeleteOrg && org
      ? () => setDialog({ kind: 'delete', target: 'org', orgId: org.id, orgName: org.name })
      : undefined,
    onDeleteSubOrg: model.subOrg?.deletable
      ? (orgId, orgName) => setDialog({ kind: 'delete', target: 'sub-org', orgId, orgName })
      : undefined,
    onCloseDialog: () => setDialog(null),
    onRemovalSubmitted: (text) => shell.toast(text),
    onSubOrgCreated: (created) => {
      setDialog(null);
      shell.toast(`已新建子组织 ${created.name}`);
    },
    onOrgDeleted: ({ orgId, orgName, target }) => {
      setDialog(null);
      setSheet(null);
      if (shell.currentOrgId === orgId) shell.setCurrentOrgId(null);
      if (target === 'org') shell.navigate({ page: 'org' });
      shell.toast(`已删除${target === 'org' ? '组织' : '子组织'} ${orgName}`);
    },
    onBack: org ? () => shell.navigate({ page: 'org', orgId: org.id }) : undefined,
    onRetry: retry,
  };
}
