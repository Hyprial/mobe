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
import { useState } from 'react';
import { useAvatars, type AvatarKey, type AvatarPorts, type ResolvedAvatar } from '../../../avatar';
import { useOrgDomain } from '../domain/context';
import type { OrgSummary } from '../domain/types';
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
  | { readonly kind: 'invite' }
  | { readonly kind: 'remove'; readonly person: PersonRow }
  | { readonly kind: 'new-sub-org' }
  | { readonly kind: 'delete-sub-org'; readonly orgId: string; readonly orgName: string };

export interface OrgManageController {
  readonly model: OrgManageModel;
  readonly avatars: ReadonlyMap<AvatarKey, ResolvedAvatar>;
  readonly dialog: OrgManageDialog | null;
  readonly onTab: (tab: OrgManageTab) => void;
  readonly onOpenMember: (personId: string) => void;
  readonly onOpenSubOrg: (orgId: string) => void;
  readonly onCloseSheet: () => void;
  readonly onInvite?: () => void;
  readonly onRemoveMember?: (person: PersonRow) => void;
  readonly onNewSubOrg?: () => void;
  readonly onDeleteSubOrg?: (orgId: string, orgName: string) => void;
  readonly onCloseDialog: () => void;
  readonly onRemovalSubmitted: (text: string) => void;
  readonly onSubOrgCreated: (org: OrgSummary) => void;
  readonly onSubOrgDeleted: (orgId: string, orgName: string) => void;
  readonly onBack?: () => void;
  readonly onRetry: () => void;
}

export function useOrgManage(
  shell: OrgEntryShell,
  route: OrgManageRoute,
  avatarPorts: AvatarPorts | undefined,
): OrgManageController {
  const domain = useOrgDomain();
  const { viewedId, detailError, retry } = useViewedOrgDetail(shell, route.orgId);
  const [sheet, setSheet] = useState<OrgManageSheet | null>(null);
  const [dialog, setDialog] = useState<OrgManageDialog | null>(null);

  const model = orgManageModel({
    snapshot: domain.snapshot,
    viewedId,
    requestedTab: route.tab,
    detailError,
    sheet,
    offers: {
      invite: domain.refusal('createInvite') === null,
      remove: domain.refusal('previewRemoveMember') === null && domain.refusal('removeMember') === null,
      createSubOrg: domain.refusal('createOrg') === null,
      deleteSubOrg: domain.refusal('previewDelete') === null && domain.refusal('deleteOrg') === null,
    },
  });
  const avatars = useAvatars(avatarPorts, (model.roster ?? []).map((person) => personAvatarKey(person.owner)));
  const org = model.org;
  const pinned = route.orgId === undefined ? {} : { orgId: route.orgId };

  return {
    model,
    avatars,
    dialog,
    onTab: (tab) => {
      setSheet(null);
      shell.navigate({ page: 'org-manage', ...pinned, tab });
    },
    onOpenMember: (personId) => setSheet({ kind: 'member', personId }),
    onOpenSubOrg: (orgId) => setSheet({ kind: 'sub-org', orgId }),
    onCloseSheet: () => setSheet(null),
    onInvite: model.canInvite ? () => setDialog({ kind: 'invite' }) : undefined,
    onRemoveMember: model.member?.removable ? (person) => setDialog({ kind: 'remove', person }) : undefined,
    onNewSubOrg: model.canCreateSubOrg ? () => setDialog({ kind: 'new-sub-org' }) : undefined,
    onDeleteSubOrg: model.subOrg?.deletable
      ? (orgId, orgName) => setDialog({ kind: 'delete-sub-org', orgId, orgName })
      : undefined,
    onCloseDialog: () => setDialog(null),
    onRemovalSubmitted: (text) => shell.toast(text),
    onSubOrgCreated: (created) => {
      setDialog(null);
      shell.toast(`已新建子组织 ${created.name}`);
    },
    onSubOrgDeleted: (orgId, orgName) => {
      setDialog(null);
      setSheet(null);
      if (shell.currentOrgId === orgId) shell.setCurrentOrgId(null);
      shell.toast(`已删除子组织 ${orgName}`);
    },
    onBack: org ? () => shell.navigate({ page: 'org', orgId: org.id }) : undefined,
    onRetry: retry,
  };
}
