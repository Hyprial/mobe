/*
 * Decision record (unavailable copy to notifications, PR 1f/F2, 2026-11-14):
 * - The unwired gateway is only the value of a shell without an org source (the
 *   default context and the signed-out shell). No page is reachable through it:
 *   the 组织 destination is hidden and the workspace renders nothing, so its
 *   answers carry no text and no invented refusal code.
 * - A gateway that does not implement an action does not define it (optional
 *   members of OrgGateway) and the control is not rendered. An action that is
 *   defined but refused returns `unavailable` with the classified refusal; the
 *   reporting wrapper below turns exactly that result kind into one
 *   notification whose subject is the visible label of the control.
 * - Self-started reads (`loadOrgDetail`) are never reported: the user did not
 *   operate anything. The autoload read of the provider uses the raw gateway.
 */
import type { MethodRefusal } from '../../../../client';
import type { UnavailableDetail } from '../../../../components/notifications';
import type { OrgDomainSnapshot, OrgGateway, OrgResult } from './types';

export const UNWIRED_SNAPSHOT: OrgDomainSnapshot = {
  status: 'unwired',
  readError: null,
  orgs: null,
  currentOrgId: null,
  nodeOwner: false,
  details: {},
  receivedInvites: null,
  inboundMigrations: null,
  outboundMigrations: {},
  thisComputer: null,
  templates: null,
  chatRefusals: {},
  agentOrgs: null,
};

export type OrgGatewayMethod = keyof OrgGateway;
export type OrgGuardKey = OrgGatewayMethod;

export const ORG_ACTION_SUBJECTS: Readonly<Record<OrgGatewayMethod, string>> = {
  createOrg: '创建',
  renameOrg: '保存组织名称',
  previewDelete: '删除组织',
  deleteOrg: '确认删除',
  createInvite: '生成邀请',
  getOrgAddress: '显示组织地址',
  previewJoin: '核对组织',
  confirmJoin: '确认加入',
  joinByLink: '加入',
  requestJoin: '申请加入',
  configureAuthorities: '管理授权设备',
  setRequestPolicy: '接受申请',
  refresh: '刷新',
  refreshShared: '刷新',
  verifyMembership: '切换组织',
  loadOrgDetail: '组织详情',
  isDetailReadPending: '组织详情',
  previewRemoveMember: '移除成员',
  removeMember: '确认移除',
  previewLeave: '离开组织',
  leaveOrg: '确认离开',
  joinAgentOrg: '加入组织',
  leaveAgentOrg: '移出',
  checkMigration: '下一步：检查',
  planMigration: '下一步：核对计划',
  submitMigration: '发起',
  startMigration: '开始迁移',
  cancelMigration: '确认取消迁移',
  rollbackMigration: '确认回滚',
};

const SELF_STARTED_READS: ReadonlySet<OrgGatewayMethod> = new Set(['loadOrgDetail', 'isDetailReadPending', 'refreshShared']);

function unavailable(): Promise<OrgResult<never>> {
  return Promise.resolve({ kind: 'unavailable' });
}

export function createUnwiredGateway(): OrgGateway {
  return {
    createOrg: unavailable,
    previewDelete: unavailable,
    deleteOrg: unavailable,
    createInvite: unavailable,
    joinByLink: unavailable,
    refresh: unavailable,
    loadOrgDetail: unavailable,
    previewRemoveMember: unavailable,
    removeMember: unavailable,
    previewLeave: unavailable,
    leaveOrg: unavailable,
  };
}

export type NotifyOrgUnavailable = (subject: string, detail?: UnavailableDetail) => void;

export function reportingGateway(gateway: OrgGateway, notify: NotifyOrgUnavailable): OrgGateway {
  const wrapped: Record<string, unknown> = {};
  for (const key of Object.keys(gateway) as OrgGatewayMethod[]) {
    const action = gateway[key] as ((...args: unknown[]) => Promise<OrgResult<unknown>>) | undefined;
    if (typeof action !== 'function') continue;
    wrapped[key] = SELF_STARTED_READS.has(key)
      ? action.bind(gateway)
      : async (...args: unknown[]): Promise<OrgResult<unknown>> => {
          const result = await action.apply(gateway, args);
          if (result.kind === 'unavailable') {
            const refusal: MethodRefusal | undefined = result.refusal;
            notify(ORG_ACTION_SUBJECTS[key], { ...refusal, source: refusal?.source ?? key });
          }
          return result;
        };
  }
  return wrapped as unknown as OrgGateway;
}
