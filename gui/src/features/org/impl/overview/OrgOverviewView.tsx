/*
 * Decision record (GUI rework P3 layer B, 2026-12-09; P3-plan §1.3, F v3 §9.1, §9.3, §9.4):
 * - The page is a `ShellPage`; its back control is the shell's (返回对话 / 返回), the page draws none.
 * - `ShellPage` takes no data attributes, so `data-page="org"` sits on the page body's root. Each tab panel carries
 *   `data-org-section="<tab>"` for the browser helpers.
 * - With no organisation the page shows its own empty state with 加入或创建组织 (S#22 lands here, not on a toast).
 *   A route organisation that is not in the list says so instead of showing another one.
 * - The title shows the organisation's square avatar and display name. The page keeps 邀请成员 for pinned
 *   organisations and when the toolbar shortcut is unavailable.
 * - Optional `notice` slot (#2671, 2026-12-24) lets `OrgOverviewRoute` compose a route-level notice (such as
 *   `LoginExpiredNotice`) at the top of `.org-overview__body` without coupling `features/org` to `features/account`.
 */
import { useEffect, useRef, type ReactNode } from 'react';
import { Avatar } from '../../../../components/avatar';
import { Button, EmptyState, ErrorState, LoadingState, Notice, Tabs } from '../../../../components/primitives';
import { ShellPage } from '../../../../components/shell';
import type { AvatarPorts } from '../../../avatar';
import type { OrgEntryShell } from '../entry/use-org-entry-controller';
import { MemberChatRecovery } from './MemberChatRecovery';
import { FilesTab, InvitesTab } from './FilesInvitesTabs';
import { ORG_TAB_LABELS, type OverviewOrg } from './org-overview-view-model';
import { MachinesTab, MembersTab, OverviewTab, SubOrgsTab } from './OverviewTabs';
import {
  useOrgOverview,
  type OrgOverviewController,
  type OrgOverviewRoute,
  type OrgPageAccess,
} from './use-org-overview-controller';
import './org-overview.css';
import type { MemberPresentationProof } from '../../../notifications';
import { sameUser } from '../domain/selectors';

function Title({ org }: { readonly org: OverviewOrg }) {
  return (
    <div className="org-overview__title">
      <Avatar subject={{ kind: 'org', name: org.name }} size={40} decorative />
      <div className="org-overview__title-text">
        <h1 className="org-overview__name ui-truncate" title={org.name}>{org.name}</h1>
      </div>
    </div>
  );
}

function TabBody({
  controller,
  people,
}: {
  readonly controller: OrgOverviewController;
  readonly people?: OrgOverviewController['model']['people'];
}) {
  const { model, avatars } = controller;
  if (model.status === 'revoked') return null;
  switch (model.tab) {
    case 'members':
      if (model.membersReadStatus !== 'ready') {
        return model.membersReadStatus === 'loading'
          ? <LoadingState title="正在读取成员" />
          : <ErrorState title="成员读取失败" message="成员名册未能确认，请重新读取。" retryable retryLabel="重新读取" onRetry={controller.onRetry} />;
      }
      return (
        <MembersTab
          key={model.org?.id}
          orgName={model.org?.name ?? ''}
          people={people ?? model.people ?? []}
          avatars={avatars}
          onMessage={controller.onMessage}
          onManage={controller.onManage}
          onInvite={controller.onInvite}
        />
      );
    case 'sub-orgs':
      return <SubOrgsTab rows={model.subOrgs} onOpen={(orgId) => controller.onOpenOrg(orgId)} onManage={controller.onManage} />;
    case 'machines':
      return model.machines ? <MachinesTab machines={model.machines} onOpenOrg={controller.onOpenOrg} /> : null;
    case 'files':
      return <FilesTab spaces={model.spaces} failed={model.filesFailed} onRefresh={controller.onRetry} />;
    case 'invites':
      return model.invite && model.org ? (
        <InvitesTab key={controller.currentOrgId} invite={model.invite} orgId={model.org.id} orgName={model.org.name}
          onManageRequests={controller.onManageRequests} />
      ) : controller.identityIssue ? (
        <Notice tone="warning" action={{ label: '重新读取', onClick: controller.onRetry }}>
          {controller.identityIssue}
        </Notice>
      ) : null;
    default:
      return (
        <OverviewTab
          stats={model.stats}
          people={model.people}
          agents={model.agents}
          avatars={avatars}
          onMessage={controller.onMessage}
        />
      );
  }
}

function Body({
  controller,
  people,
  memberPresentationIssue,
}: {
  readonly controller: OrgOverviewController;
  readonly people?: OrgOverviewController['model']['people'];
  readonly memberPresentationIssue?: string;
}): ReactNode {
  const { model } = controller;
  switch (model.status) {
    case 'loading':
      return <LoadingState title="正在读取组织" />;
    case 'error':
      return (
        <ErrorState
          title="组织读取失败"
          message={model.error ?? ''}
          retryable
          retryLabel="重新读取"
          onRetry={controller.onRetry}
        />
      );
    case 'empty':
      return (
        <div className="org-overview__empty">
          <EmptyState
            title="先加入或创建一个组织，才能邀请成员"
            action={controller.onJoinOrCreate ? { label: '加入或创建组织', onClick: controller.onJoinOrCreate } : undefined}
          />
          {controller.onRequestJoin ? (
            <Button variant="secondary" onClick={controller.onRequestJoin}>申请加入组织</Button>
          ) : null}
        </div>
      );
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
            label="组织页签"
            value={model.tab}
            items={model.tabs.map((tab) => ({ id: tab, label: ORG_TAB_LABELS[tab] }))}
            onChange={controller.onTab}
            className="org-overview__tabs"
          />
          <section className="org-overview__panel" role="tabpanel" aria-label={ORG_TAB_LABELS[model.tab]} data-org-section={model.tab}>
            {(model.tab === 'overview' || model.tab === 'members') &&
              (controller.identityIssue || memberPresentationIssue || (controller.onMessage && model.people?.some(person => person.target === undefined))) && (
                <MemberChatRecovery
                  state={controller.identityRetry}
                  issue={controller.identityIssue && model.people
                    ? `旧名单，仅供查看。${controller.identityIssue}`
                    : memberPresentationIssue ?? controller.identityIssue}
                  onRetry={controller.onRetry}
                />
              )}
            <TabBody controller={controller} people={people} />
          </section>
        </>
      );
  }
}

export interface OrgOverviewViewProps {
  readonly controller: OrgOverviewController;
  readonly notice?: ReactNode;
  readonly onMembersPresented?: (proof: MemberPresentationProof, isLive?: () => boolean) => void;
  readonly expectedOrgId?: string;
  readonly expectedSpaceId?: string | null;
  readonly expectedAccount?: string | null;
  readonly notificationTarget?: boolean;
}

export function OrgOverviewView({ controller, notice, onMembersPresented, expectedOrgId, expectedSpaceId, expectedAccount, notificationTarget = false }: OrgOverviewViewProps) {
  const { model } = controller;
  const org = model.org;
  const readable = expectedAccount !== null && expectedAccount !== undefined
    && model.people?.some((person) => person.isMe && sameUser(person.owner, expectedAccount)) === true;
  const rowsMatchSpace = model.people?.every((person) => person.spaceId === org?.spaceId) === true;
  const networkMatchesOrg = model.networkOrgIds?.includes(org?.id ?? '') === true
    && !model.networkUnavailableOrgs.some((item) => item.org === org?.id);
  const memberPresentationIsVerified = notificationTarget
    && model.status === 'ready'
    && model.tab === 'members'
    && org !== null
    && (expectedOrgId === undefined || org.id === expectedOrgId)
    && expectedSpaceId !== undefined
    && expectedSpaceId !== null
    && org.spaceId !== null
    && org.spaceId === expectedSpaceId
    && model.people !== null
    && model.membersReadStatus === 'ready'
    && controller.detailMembersStatus === 'ready'
    && readable
    && rowsMatchSpace
    && networkMatchesOrg
    && controller.identityIssue === undefined;
  const memberPresentationIssue = notificationTarget
    && model.status === 'ready'
    && model.tab === 'members'
    && !memberPresentationIsVerified
    ? controller.identityIssue
      ? `成员名册无法核验。${controller.identityIssue}`
      : '成员名册尚未通过当前账号、组织和空间核验，请重新读取。'
    : undefined;
  const people = notificationTarget && model.tab === 'members' && !memberPresentationIsVerified ? [] : model.people;
  const presentationLive = useRef(true);
  useEffect(() => {
    presentationLive.current = true;
    return () => { presentationLive.current = false; };
  }, []);
  useEffect(() => {
    const currentOrg = model.org;
    if (memberPresentationIsVerified && currentOrg !== null && currentOrg.spaceId && expectedOrgId) {
      const proof: MemberPresentationProof = {
        orgId: expectedOrgId,
        spaceId: currentOrg.spaceId,
        readable,
      };
      onMembersPresented?.(proof, () => presentationLive.current
        && memberPresentationIsVerified
        && model.membersReadStatus === 'ready'
        && controller.detailMembersStatus === 'ready');
    }
  }, [expectedOrgId, memberPresentationIsVerified, model.org, onMembersPresented]);
  const headerInvite = model.tab === 'members' ? undefined : controller.onInvite;
  return (
    <ShellPage
      title={org ? <Title org={org} /> : '组织'}
      actions={(model.tab === 'overview' && controller.onManage) || headerInvite ? (
        <>
          {model.tab === 'overview' && controller.onManage ? (
            <Button variant="secondary" size="sm" onClick={controller.onManage}>编辑组织</Button>
          ) : null}
          {headerInvite ? <Button variant="primary" size="sm" onClick={headerInvite}>邀请成员</Button> : null}
        </>
      ) : undefined}
      className="org-overview"
    >
      {controller.checking ? <LoadingState title="正在核对组织成员资格" /> : null}
      <div className="org-overview__body" data-page="org" hidden={controller.checking} inert={controller.checking}>
        {model.status === 'revoked' ? null : notice}
        <Body controller={controller} people={people} memberPresentationIssue={memberPresentationIssue} />
      </div>
    </ShellPage>
  );
}

export interface OrgOverviewScreenProps {
  readonly shell: OrgEntryShell;
  readonly route: OrgOverviewRoute;
  readonly access: OrgPageAccess;
  readonly avatarPorts?: AvatarPorts;
  readonly notice?: ReactNode;
  readonly onMembersPresented?: (proof: MemberPresentationProof, isLive?: () => boolean) => void;
  readonly expectedOrgId?: string;
  readonly expectedSpaceId?: string | null;
  readonly expectedAccount?: string | null;
  readonly navigationInstance?: number;
  readonly notificationTarget?: boolean;
}

export function OrgOverviewScreen({ shell, route, access, avatarPorts, notice, onMembersPresented, expectedAccount, expectedSpaceId, navigationInstance, notificationTarget }: OrgOverviewScreenProps) {
  return <OrgOverviewView controller={useOrgOverview(shell, route, access, avatarPorts, navigationInstance)} notice={notice}
    onMembersPresented={onMembersPresented} expectedOrgId={route.orgId} expectedSpaceId={expectedSpaceId} expectedAccount={expectedAccount}
    notificationTarget={notificationTarget} />;
}
