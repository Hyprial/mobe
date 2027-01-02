/*
 * Decision record (GUI rework P3 layer C, 2026-12-09; P3-plan §1.4, F v3 §9.1, §9.3):
 * - The page is a `ShellPage` titled 管理组织 with the organisation's name and path; back goes to the overview
 *   with 返回组织 (a sub-page, so it passes both `onBack` and `backLabel`). The page draws no back control itself.
 * - `data-page="org-manage"` sits on the body's root; each tab panel carries `data-org-section="<tab>"`.
 * - Each tab opens with one sentence on what it holds; the prototype's sentences about the org cell's roster and
 *   cell versions are left out (§4.1-2). There is no footer: no 检查并发布 and no 放弃改动 (owner #16).
 * - Rows open a sheet beside the list; dialogs (invite, remove, new and delete sub-organisation) are one at a time.
 *   The invite dialog is the overview's, not a copy.
 */
import type { ReactNode } from 'react';
import { Avatar } from '../../../../components/avatar';
import { Button, EmptyState, ErrorState, Field, ListRow, LoadingState, Notice, Tabs } from '../../../../components/primitives';
import { ShellPage } from '../../../../components/shell';
import type { AvatarPorts } from '../../../avatar';
import { DeleteOrgDialog } from '../dialogs/DeleteOrgDialog';
import { InviteDialog } from '../dialogs/InviteDialog';
import { NewSubOrgDialog } from '../dialogs/NewSubOrgDialog';
import { RemoveMemberDialog } from '../dialogs/RemoveMemberDialog';
import { useOrgDomain } from '../domain/context';
import { orgPermissions } from '../domain/selectors';
import { OrgAddressPanel, RequestPolicyControl } from '../request/OrgRequestPanels';
import type { OrgEntryShell } from '../entry/use-org-entry-controller';
import { personAvatarKey } from '../overview/use-org-overview-controller';
import { AgentDirectory } from './agents/AgentDirectory';
import { AuthorityControls } from './AuthorityControls';
import { MemberSheet } from './MemberSheet';
import { ORG_MANAGE_TAB_LABELS } from './org-manage-view-model';
import { SubOrgSheet } from './SubOrgSheet';
import { useOrgManage, type AgentAccess, type OrgManageController, type OrgManageRoute } from './use-org-manage-controller';
import './org-manage.css';

const TAB_LEADS = {
  basics: '组织的名称与所有者。',
  roster: '组织里的成员与他们的设备。点一行查看成员。',
  agents: '这里只管理 Agent 在组织名录中的显示。添加后，群成员和服务授权保持不变。',
  'sub-orgs': '你已加入的子组织。子组织的设备由根组织管理。',
} as const;

function Basics({ controller }: { readonly controller: OrgManageController }) {
  const { model } = controller;
  const { snapshot, gateway, guard } = useOrgDomain();
  if (!model.org) return null;
  const org = snapshot.orgs?.find(({ id }) => id === model.org?.id) ?? null;
  const api = { org, detail: snapshot.details[model.org.id] ?? null, gateway, guard };
  const perms = orgPermissions(org, snapshot);
  return (
    <>
      <dl className="org-manage__facts">
        <div>
          <dt>组织名称</dt>
          <dd>{model.org.name}</dd>
        </div>
        <div>
          <dt>所有者</dt>
          <dd>{model.ownerLabel}</dd>
        </div>
      </dl>
      {(controller.onRenameStart || controller.onCopySpaceId) && !controller.rename.editing ? (
        <div className="org-manage__actions">
          {controller.onRenameStart ? <Button variant="secondary" size="sm" onClick={controller.onRenameStart}>编辑名称</Button> : null}
          {controller.onCopySpaceId ? <Button variant="secondary" size="sm" onClick={controller.onCopySpaceId}>复制空间 ID</Button> : null}
        </div>
      ) : null}
      {controller.rename.editing ? (
        <div className="org-manage__rename">
          <Field
            label="组织名称"
            htmlFor={`org-name-${model.org.id}`}
            hint="名称仅用于显示，不改变组织 ID。可使用中文、空格和标点。"
            error={controller.rename.fieldError ?? undefined}
            required
          >
            <input
              id={`org-name-${model.org.id}`}
              className="org-manage__name-input"
              value={controller.rename.draft}
              autoComplete="off"
              disabled={controller.rename.busy}
              onChange={(event) => controller.onRenameDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.nativeEvent.isComposing) return;
                if (event.key === 'Enter') {
                  event.preventDefault();
                  controller.onRenameSave?.();
                }
              }}
            />
          </Field>
          <div className="org-manage__actions">
            <Button variant="primary" size="sm" loading={controller.rename.busy} disabled={controller.rename.busy} onClick={controller.onRenameSave}>保存名称</Button>
            <Button variant="secondary" size="sm" disabled={controller.rename.busy} onClick={controller.onRenameCancel}>取消编辑</Button>
          </div>
          {controller.rename.outcome ? (
            <Notice tone={controller.rename.outcome.tone} role="alert">{controller.rename.outcome.text}</Notice>
          ) : null}
        </div>
      ) : null}
      {org ? <AuthorityControls key={`authority-${org.id}`} org={org} /> : null}
      {perms.invite ? (
        <div key={model.org.id}>
          <OrgAddressPanel api={api} />
          <RequestPolicyControl api={api} />
        </div>
      ) : null}
      {controller.onDeleteOrg ? (
        <section className="org-manage__panel" aria-label="危险操作">
          <h2 className="org-manage__lead">危险操作</h2>
          <div className="org-manage__actions">
            <Button variant="danger" size="sm" onClick={controller.onDeleteOrg}>删除组织</Button>
          </div>
        </section>
      ) : null}
    </>
  );
}

function Roster({ controller }: { readonly controller: OrgManageController }) {
  const { model, avatars } = controller;
  return (
    <>
      {model.rosterIssue && (
        <Notice
          tone="warning"
          title={model.roster === null ? '成员名册读取失败' : '旧名单，仅供查看'}
          action={{ label: '重新读取', onClick: controller.onRetry }}
        >
          {model.rosterIssue}
        </Notice>
      )}
      {controller.onInvite ? (
        <div className="org-manage__actions">
          <Button variant="secondary" size="sm" onClick={controller.onInvite}>邀请成员</Button>
        </div>
      ) : null}
      <ul className="org-manage__list">
        {(model.roster ?? []).map((person) => {
          const avatar = avatars.get(personAvatarKey(person.owner));
          return (
            <li key={person.id}>
              <ListRow
                leading={<Avatar subject={{ kind: 'person', name: person.name, look: avatar?.look ?? null, image: avatar?.image ?? null }} size={32} decorative />}
                title={person.name}
                subtitle={person.isMe ? `${person.subtitle} · 我` : person.subtitle}
                selected={model.member?.person.id === person.id}
                onClick={() => controller.onOpenMember(person.id)}
              />
            </li>
          );
        })}
      </ul>
    </>
  );
}

function SubOrgs({ controller }: { readonly controller: OrgManageController }) {
  const { model } = controller;
  return (
    <>
      {controller.onNewSubOrg ? (
        <div className="org-manage__actions">
          <Button variant="secondary" size="sm" onClick={controller.onNewSubOrg}>新建子组织</Button>
        </div>
      ) : null}
      {model.subOrgs.length === 0 ? <p className="org-manage__hint">还没有你已加入的子组织。</p> : (
        <ul className="org-manage__list">
          {model.subOrgs.map((row) => (
            <li key={row.id}>
              <ListRow
                leading={<Avatar subject={{ kind: 'org', name: row.name }} size={32} decorative />}
                title={row.name}
                subtitle={row.subtitle}
                selected={model.subOrg?.id === row.id}
                onClick={() => controller.onOpenSubOrg(row.id)}
              />
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

function Sheet({ controller }: { readonly controller: OrgManageController }): ReactNode {
  const { model, avatars } = controller;
  if (model.tab === 'roster' && model.member) {
    return (
      <MemberSheet
        sheet={model.member}
        avatar={avatars.get(personAvatarKey(model.member.person.owner))}
        onClose={controller.onCloseSheet}
        onRemove={controller.onRemoveMember}
      />
    );
  }
  if (model.tab === 'sub-orgs' && model.subOrg) {
    return <SubOrgSheet sheet={model.subOrg} onClose={controller.onCloseSheet} onDelete={controller.onDeleteSubOrg} />;
  }
  return null;
}

function Body({ controller }: { readonly controller: OrgManageController }): ReactNode {
  const { model } = controller;
  switch (model.status) {
    case 'loading':
      return <LoadingState title="正在读取组织" />;
    case 'error':
      return <ErrorState title="组织读取失败" message={model.error ?? ''} retryable retryLabel="重新读取" onRetry={controller.onRetry} />;
    case 'empty':
      return <EmptyState title="还没有可以管理的组织" />;
    case 'missing':
      return <EmptyState title="这个组织不在你的组织列表里" description="它可能已被删除，或你已离开。" />;
    default:
      return (
        <>
          {model.error !== null ? (
            <Notice tone="danger" title="组织读取失败" action={{ label: '重新读取', onClick: controller.onRetry }}>
              {model.error}
            </Notice>
          ) : null}
          <Tabs
            label="管理组织页签"
            value={model.tab}
            items={model.tabs.map((tab) => ({ id: tab, label: ORG_MANAGE_TAB_LABELS[tab] }))}
            onChange={controller.onTab}
            className="org-manage__tabs"
          />
          <div className="org-manage__split">
            <section className="org-manage__panel" role="tabpanel" aria-label={ORG_MANAGE_TAB_LABELS[model.tab]} data-org-section={model.tab}>
              <p className="org-manage__lead">{TAB_LEADS[model.tab]}</p>
              {model.tab === 'roster' ? <Roster controller={controller} />
                : model.tab === 'agents' && controller.agentAccess && model.org?.spaceId ? (
                  <AgentDirectory key={JSON.stringify([controller.agentAccess.owner, controller.currentOrgId, model.org.id, model.org.spaceId])}
                    target={{ id: model.org.id, spaceId: model.org.spaceId, owner: controller.agentAccess.owner }}
                    name={model.org.name} onCreate={controller.onCreateAgent} />
                ) : model.tab === 'sub-orgs' ? <SubOrgs controller={controller} />
                  : <Basics controller={controller} />}
            </section>
            <Sheet controller={controller} />
          </div>
        </>
      );
  }
}

function Dialogs({ controller }: { readonly controller: OrgManageController }): ReactNode {
  const { model, dialog } = controller;
  if (!dialog) return null;
  if (dialog.kind === 'delete') {
    return (
      <DeleteOrgDialog
        key={dialog.orgId}
        orgId={dialog.orgId}
        orgName={dialog.orgName}
        target={dialog.target}
        onDeleted={() => controller.onOrgDeleted(dialog)}
        onClose={controller.onCloseDialog}
      />
    );
  }
  const org = model.org;
  if (dialog.kind === 'invite') {
    return <InviteDialog orgId={dialog.orgId} orgName={org?.name ?? ''}
      paused={!org || controller.checking} onClose={controller.onCloseDialog} />;
  }
  if (!org) return null;
  switch (dialog.kind) {
    case 'remove':
      return (
        <RemoveMemberDialog
          orgId={org.id}
          orgName={org.name}
          person={{ id: dialog.person.id, name: dialog.person.name }}
          targetCurrent={model.member?.removable === true && dialog.person.id === model.member.person.id
            && dialog.person.target === model.member.person.target}
          subSeat={model.isSub}
          onSubmitted={controller.onRemovalSubmitted}
          onClose={controller.onCloseDialog}
        />
      );
    case 'new-sub-org':
      return <NewSubOrgDialog parentId={org.id} parentName={org.name} onCreated={controller.onSubOrgCreated} onClose={controller.onCloseDialog} />;
  }
}

export function OrgManageView({ controller }: { readonly controller: OrgManageController }) {
  const org = controller.model.org;
  return (
    <ShellPage
      title={org ? `管理组织 · ${org.name}` : '管理组织'}
      onBack={controller.onBack}
      backLabel={controller.onBack ? '返回组织' : undefined}
      className="org-manage"
    >
      <div className="org-manage__body" data-page="org-manage">
        <Body controller={controller} />
      </div>
      <Dialogs controller={controller} />
    </ShellPage>
  );
}

export interface OrgManageScreenProps {
  readonly shell: OrgEntryShell;
  readonly route: OrgManageRoute;
  readonly avatarPorts?: AvatarPorts;
  readonly agentAccess?: AgentAccess;
}

export function OrgManageScreen({ shell, route, avatarPorts, agentAccess }: OrgManageScreenProps) {
  return <OrgManageView controller={useOrgManage(shell, route, avatarPorts, agentAccess)} />;
}
