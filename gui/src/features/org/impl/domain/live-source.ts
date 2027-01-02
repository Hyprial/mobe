/**
 * 真实组织数据源：org 生命周期 + 当前组织明细 + OrgFS 文件动作。
 *
 * 决策（org-members 第一批，2026-11-02）
 * - 第一批只有 org.list / org.fetch 已准入；后续批次已补齐下列方法。
 * - org.list 发布 authorityDevice（boolean|null；缺失按 null 处理，不推断）；ownerLabel 仍不发布。
 *   kind 优先使用 org.list 的个人/工作分类，ownerLabel 为 null（界面显示“状态未确认”），authorityDevice 只用后端值。
 *   `org` 保留为稳定 ID，`name` 只来自回执或列表；名称未到显示“名称同步中”，不从 ID 推导。
 * - org.list 的 current 只用于首次本地选择。保留仍在列表里的旧选择，否则取 daemon 当前行或第一行；
 *   这不代表后端已设置当前组织；设置动作只更改 GUI 本地选择。
 * - #1281 同步名册时仅重读原组织的成员。新一轮详情读取、目录切换或离开页面会使旧响应失效。
 * - org.fetch 是写：只在用户点“同步组织配置”时调用；超时或中断返回“结果未知”，
 *   不自动重试，也不把候选写成已采信。
 * - org.list 的主读路径把读取状态写进快照：请求前置 loading，成功置 ready，失败置 error
 *   并保留 readError。页面据此显示“正在读取”或错误原因与刷新入口，不把首次失败当成
 *   未接入或空数据；autoload 只消费该状态，不触发 org.fetch。
 * - 写动作按共享 ClientError 的 dispatch 语义分类：dispatch 为 unknown（损坏的响应、
 *   HTTP 拒绝、超时/中断等）说明结果未知，保留 code 并提示未自动重试；只有明确
 *   not-dispatched 的失败才是普通失败。请求返回后的结果校验失败
 *   （`OrgResultShapeError`）同样带稳定 code 与 unknown，不能降级成普通失败。
 *
 * 决策（org 生命周期第二批，2026-11-02）
 * - createOrg 由调用方的一次创建意图提供 spaceId，以 `{name, spaceId, parent?}` 调用 org.create；成功
 *   后先 refresh() 再读 org.list 的同一行作为返回值（role/state/机器数由列表补齐）。
 *   `published`/`devicePublished` 任一为 false 都按失败返回：组织空间可能已建，但设备
 *   记录没有发布，界面不得显示“创建成功”。dispatch=unknown 只报结果未知，不自动重试。
 *   2026-11-08：显式 tailnetInitialized=false 且两个发布标志为 null 时，只确认本地
 *   组织创建；发布未尝试，不改写标志，也不将它误报为响应格式未知或引导重复创建。
 * - createInvite 直接返回链接/命令/本地过期时间；链接是凭据，只存在调用方与对话框。
 * - dev 同步期间隐藏旧账号邀请入口；旧表单传入账号时拒绝发出无绑定邀请。
 *   的临时状态里，不写 URL、localStorage、sessionStorage、日志或遥测。
 * - joinByLink 只在 org.join 成功返回后，按真实 steps 顺序回调 onStep，然后 refresh()
 *   让新成员身份进入列表；失败不回调任何步骤，也不把未知结果改写成成功。写操作从不
 *   自动重试。
 *
 * 决策（org 全方法接线，2026-11-02）
 * - refresh 除 org.list 外读取当前组织的 org.network/hosts/orgfs.spaces/members/status/ls；
 *   单项失败保持 null/空，页面显示“状态未确认”，不把详情读取失败说成组织列表失败。
 * - 成员页的人来自 orgfs.members：space owner 标 owner，其余标 member；isMe 用
 *   org.network.self.owner 比较，machineIds 用 directory.owner 关联。读不到成员或
 *   无法确定 space owner 时 people 保持 null，不显示猜测的成员列表。
 * - leave/remove 先预览并保存 daemon 的 operationId/deviceIds（remove 另存 expectedRevision，
 *   leave 是本机离开、没有修订号，以 operationId 防过期）；确认时原样提交，过期统一返回
 *   failed.code='stale'，不自动重放。
 * - repair/delete/publish 直接走 org.repair/org.delete/org.publish；publish 失败不显示
 *   “已重试成功”，delete 被 daemon 拒绝时如实显示错误。
 * - delete 是 org.delete 预览加确认两步（OC7），两步是两个用户动作：对话框打开时 previewDelete 发一次
 *   org.delete 读预览并展示；点确认时 deleteOrg 发一次带预览 operationId 的 org.delete，随后刷新列表。
 *   确认失败后对话框自动再读一次预览，这是恢复读取，不是第二个用户动作。预览已是
 *   complete 时刷新列表并按已删除处理。预览阶段失败时 daemon 什么都没写，按删除专用
 *   文案显示（AUTHORITY_REQUIRED 说明要到管理设备删除，不借用邀请文案）。确认阶段失败或阶段不是
 *   complete 时，删除可能已部分执行：先刷新列表，再提示“可能已部分执行、再次删除并确认会继续”；
 *   OPERATION_CONFLICT（子组织）在写入前拒绝，提示未删除。REMOVAL_CONFIRMATION_STALE 与
 *   AUTHORITY_REQUIRED 不断言删除结果：竞争或续删时组织可能已经删除，只提示列表已刷新、仍在列表中再删。
 * - 文件页只读空间和目录元数据；不读取正文、原始编辑版本或回收站。
 * - 2026-11-22（G1）：移除 link.*（link.add/link.drop/link.list）调用及 addLink/revokeLink 网关成员。
 * - claimInvite / 模板 / 配置采信 / 迁移 / Agent-org 等
 *   没有 daemon 方法的动作不在网关里定义，对应控件不渲染。renameOrg 只经 org.rename 写入，
 *   回执后按同一稳定 ID 重读；列表未确认回执名称时返回已提交但未确认，不伪造成功。
 * - 首次自动读取在发出前被拒绝时状态回到 unwired，导航入口与页面随之消失；用户发起的刷新保留原数据。
 *
 * 决策（Agent 目录与“我的”，owner 2026-11-21）
 * - refresh 只读一次 targets(kind=agent)，不再读 agent.list：一次用户动作不再扇出多个 daemon 读取
 *   再由 GUI 拼接。名称取 row.displayName（本机行是注册表显示名，远端行是发布的名字）；
 *   机器取 targetUri 的机器段；本机无组织的 Agent 也是 targets 行（无 orgs），agentOrgs 记为 []。
 * - “我的” = 本用户的 Agent，包含其它设备上的：Agent 主人（targetUri 的用户段）与
 *   org.network.self.owner 用 sameUser 比较。self 只在当前组织的明细读取里可得，所以 mine 在
 *   detailFor 里判定；self.owner 未知（读取失败/缺失/null/空串）时 mine 保持缺省（未判定），
 *   既不写 false 也不写 true，拓扑据此显示“状态未确认”。
 *   其它组织的目录行（orgAgentDirectory）没有明细读取，mine 缺省，不猜。
 * - 不增加“在本机”的设备规则：拓扑页签在 live 数据源不提供（method-access.ts 的
 *   LIVE_UNPROVIDED_TABS），且发送 link（link.*）正由另一条线从产品中移除；
 *   为隐藏且将被删除的功能建设设备规则不值得，所以 mine 只按用户判定。
 *
 * 决策（组织与通讯录重做，2026-12-09）
 * - org.list 的 `parent` / `tailnetId` 映射为 `OrgSummary.parentId` / `tailnetId`，缺省为
 *   null；组织树、子组织与根组织都由 selectors 按 parentId 求出，不另读。
 * - createOrg 带可选 parent 新建子组织；名字规则与根组织相同，spaceId 由各自对话框意图持有。
 *   2026-12-24（#1672）：SUBMIT_OUTCOME_UNKNOWN 且 commitState 为 saved / unknown 时，返回该状态和
 *   daemon 的原文，提示由对话框按自己的按钮名给出；不重读列表，因为要做的是用同一 spaceId 再发一次，由那次成功后刷新。
 * - `currentOrgId` 只取 daemon 标记的行，缺省取第一行；指定刷新目标只决定读取哪个组织的明细。
 * - 明细重读共享每个组织的读取代次，列表刷新另有全局代次；过期结果与过期失败都不再生效。
 *
 * 决策（组织地址、申请加入与接受申请开关，2026-12-09）
 * - `org.network` 的 `acceptRequests[org]` 映射到 `OrgDetail.acceptRequests`；
 *   键缺失或读取失败且无已确认值时保持 `null`（状态未知）。
 * - `org.network` 的 `requestMailboxOpen[org]` 映射到 `OrgDetail.requestMailboxOpen`；仅 `false`
 *   显示“需要邀请”。开启接受申请成功后清为 `null`，写入前发出的旧读取不再把它带回。
 * - `getOrgAddress` / `requestJoin` / `setRequestPolicy` 分别调用 `org.address` /
 *   `org.request` / `org.request_policy.set`；`DomainError.data` 中的 `requestId` 与
 *   `retryAfterMs` 透传到失败结果供 `REQUEST_PENDING` 与 `RATE_LIMITED` 展示。
 * - `setRequestPolicy` 以返回的 `accept` 更新策略；在途明细仍发布，策略字段保留更新后的值。
 */
import {
  accessRefusal,
  ClientError,
  DomainError,
  methodRefusal,
  type MethodAccess,
  EnvelopeError,
  HttpError,
  TransportError,
} from '../../../../client';
import type { OrgStore, OrgDomainSource } from '../domain/context';
import { isCanonicalUserUri } from '../../../../lib/user-address';
import { listedRequestOrg, needsMembershipCheck, resolveRequestOrg, sameMembershipSnapshot } from './membership';
import { accessDenied, identityFailure, identityMessage, missingSeat, sameRosterScope, temporaryRosterFailure } from './roster/identity';
import { createRosterAccess, membershipRevoked } from './roster/access';
import { UNWIRED_SNAPSHOT } from '../domain/unwired';
import { orgMethodRefusal, orgTabProvided, orgTabRefusal } from '../api/method-access';
import { LOGIN_BUSY_FAILURE, LOGIN_SERVICE_BUSY, ORG_COPY, ORG_DELETE_REASONS, ORG_FAILURE_REASONS, ORG_LOCAL_FAILURE, ORG_LOCAL_PHASES } from '../domain/copy';
import { peopleFromMembers, sameUser } from '../domain/selectors';
import type {
  OrgDetail,
  OrgDomainSnapshot,
  OrgAgentRecord,
  OrgFileEntry,
  OrgGateway,
  OrgLifecycle,
  OrgMachineRecord,
  OrgResult,
  OrgRole,
  OrgSpace,
  OrgSummary,
  PendingRoster,
} from './types';
import type { OrgNetworkResult } from '../../../../client/generated/types';
import { networkViewFor } from './network/network-view';
import {
  createOrgfsRequestApi,
  type OrgfsRequestApi,
  type OrgfsNodeView,
  type OrgfsSpaceView,
} from '../api/orgfs-request-api';
import {
  OrgRemovalStaleError,
  OrgDeletePendingError,
  OrgResultShapeError,
  createOrgRequestApi,
  type OrgCreateOutcome,
} from '../api/org-request-api';
import type { OrgBackendClient } from '../api/backend';
import { createManagedAgents } from '../api/managed-agents';
import { createAgentOrgListingApi } from '../api/agent-org-listing';
import {
  createOrgRequestActions,
  errorMetadata,
  readAcceptRequests,
  readRequestMailboxOpen,
} from '../request/request-actions';

function roleOf(value: string | null): OrgRole | null {
  return value === 'owner' || value === 'member' ? value : null;
}

function lifecycleOf(state: string): OrgLifecycle {
  switch (state) {
    case 'active':
    case 'legacy-active':
      return 'active';
    case 'creating':
      return 'creating';
    case 'partial':
      return 'partial';
    default:
      return 'unknown';
  }
}

function loginBusy(error: unknown): boolean {
  if (!(error instanceof DomainError) || error.code !== 'unavailable') return false;
  return (error.data as { readonly leg?: unknown } | null | undefined)?.leg === 'login-busy';
}

function reasonFor(error: unknown): string {
  if (loginBusy(error)) return LOGIN_BUSY_FAILURE;
  if (error instanceof DomainError) {
    const phase = (error.data as { readonly phase?: unknown } | null | undefined)?.phase;
    if (error.code === 'SERVICE_UNAVAILABLE' && typeof phase === 'string' && ORG_LOCAL_PHASES.has(phase)) {
      return ORG_LOCAL_FAILURE;
    }
    return ORG_FAILURE_REASONS[error.code] ?? error.message;
  }
  if (error instanceof TransportError) {
    return ORG_COPY.transportReasons[error.kind] ?? error.message;
  }
  if (error instanceof HttpError) {
    return ORG_COPY.httpFailed(error.status);
  }
  if (error instanceof EnvelopeError) {
    return ORG_COPY.responseUnreadable;
  }
  return error instanceof Error ? error.message : ORG_COPY.unknown;
}

function unknownOutcome(error: unknown): boolean {
  return (
    (error instanceof ClientError && error.dispatch === 'unknown') ||
    error instanceof OrgResultShapeError
  );
}

function errorCode(error: unknown): string | undefined {
  if (loginBusy(error)) return LOGIN_SERVICE_BUSY;
  if (error instanceof ClientError) return error.code;
  if (error instanceof OrgResultShapeError) return error.code;
  return undefined;
}

type OrgFailure = Extract<OrgResult<never>, { readonly kind: 'failed' | 'unavailable' }>;

function failed(error: unknown): OrgFailure {
  const refusal = methodRefusal(error);
  if (refusal !== null) return { kind: 'unavailable', refusal };
  const code = errorCode(error);
  const unknown = unknownOutcome(error);
  return {
    kind: 'failed',
    message: reasonFor(error),
    ...(code === undefined ? {} : { code }),
    ...(unknown ? { unknown: true as const } : {}),
    ...errorMetadata(error),
  };
}

function withMessage(failure: OrgFailure, message: string): OrgResult<never> {
  return failure.kind === 'unavailable' ? failure : { ...failure, message };
}

/** `org.join` alone answers an earlier request of this device with REQUEST_PENDING and `earlierRequest`. */
function earlierRequest(code: string | undefined, error: unknown): boolean {
  const data = error instanceof DomainError ? (error.data as { readonly earlierRequest?: unknown } | null | undefined) : null;
  return code === 'REQUEST_PENDING' && data?.earlierRequest === true;
}

function unknownFailure(error: unknown, message: string): OrgResult<never> {
  const code = errorCode(error);
  return {
    kind: 'failed',
    ...(code === undefined ? {} : { code }),
    message,
    unknown: true,
  };
}

function createToRepeat(error: unknown): OrgResult<never> | null {
  if (!(error instanceof DomainError) || error.code !== 'SUBMIT_OUTCOME_UNKNOWN') return null;
  const state = (error.data as { readonly commitState?: unknown } | null | undefined)?.commitState;
  if (state !== 'saved' && state !== 'unknown') return null;
  return { kind: 'failed', code: error.code, message: error.message, unknown: true, commitState: state };
}

function isStale(error: unknown): boolean {
  return (
    error instanceof OrgRemovalStaleError ||
    (error instanceof ClientError && error.code === 'REMOVAL_CONFIRMATION_STALE')
  );
}

const REFUSED_BEFORE_WRITE: ReadonlySet<string> = new Set(['AUTHORITY_REQUIRED', 'OPERATION_CONFLICT']);

function deleteFailure(error: unknown): OrgFailure {
  const reason = error instanceof ClientError ? ORG_DELETE_REASONS[error.code] : undefined;
  if (reason === undefined || !(error instanceof ClientError)) return failed(error);
  const message = error.code === 'OPERATION_CONFLICT' ? `${reason}${error.message}` : reason;
  return { kind: 'failed', code: error.code, message };
}

function deleteConfirmFailure(error: unknown): OrgFailure {
  if (error instanceof OrgDeletePendingError) {
    return {
      kind: 'failed',
      message: ORG_COPY.deletePartial(ORG_COPY.deletePhase(error.phase)),
    };
  }
  if (isStale(error)) return { kind: 'failed', code: 'stale', message: ORG_COPY.deleteStale };
  const failure = deleteFailure(error);
  if (failure.kind === 'unavailable') return failure;
  if (error instanceof ClientError && REFUSED_BEFORE_WRITE.has(error.code)) return failure;
  return {
    ...failure,
    message: ORG_COPY.deletePartial(failure.message),
    ...(unknownOutcome(error) ? { unknown: true as const } : {}),
  };
}

function staleFailure(): OrgResult<never> {
  return { kind: 'failed', code: 'stale', message: ORG_COPY.previewChanged };
}

function clockNow(): string {
  const now = new Date();
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${pad(now.getHours())}:${pad(now.getMinutes())}`;
}

function fileKind(kind: OrgfsNodeView['kind']): OrgFileEntry['kind'] {
  return kind === 'dir' ? 'folder' : 'file';
}

function fileVersion(version: string): number {
  const parsed = Number.parseInt(version, 10);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : 0;
}

function fileEntry(node: OrgfsNodeView): OrgFileEntry {
  return {
    path: node.path,
    name: node.name,
    kind: fileKind(node.kind),
    modifiedBy: node.modified_by,
    modifiedAt: '',
    version: fileVersion(node.version),
  };
}

function machineStatus(
  presence: string | undefined,
  hostStatus: 'online' | 'unknown' | undefined,
): OrgMachineRecord['status'] {
  if (hostStatus === 'online' || presence === 'online') return 'online';
  if (presence === 'offline') return 'offline';
  return 'unknown';
}

function detailFor(
  org: string,
  spaceId: string | null,
  network: OrgNetworkResult | null,
  hosts: readonly {
    readonly nodeId: string;
    readonly status: 'online' | 'unknown';
  }[],
  spaces: readonly OrgfsSpaceView[],
  members: Awaited<ReturnType<OrgfsRequestApi['members']>> | null,
  agents: readonly OrgAgentRecord[] | null,
  nodes: readonly OrgfsNodeView[],
  filesStatus: 'ready' | 'error',
  healthy: boolean,
  acceptRequests: boolean | null,
  membersStatus: OrgDetail['membersStatus'],
): OrgDetail {
  const hostStatus = new Map(hosts.map((host) => [host.nodeId, host.status]));
  const rows = network?.directory?.[org] ?? [];
  // A failed org.network read is unknown, not an empty machine list: the
  // section renders its refresh/unknown block instead of claiming zero.
  const machines: OrgMachineRecord[] | null =
    network === null
      ? null
      : rows.map((row) => ({
          id: row.deviceId,
          hostname: row.machineFingerprint || row.deviceId,
          system: '',
          joinedAt: row.firstPublishedAt ?? row.updatedAt,
          status: machineStatus(row.presence, hostStatus.get(row.deviceId)),
          current: network.self?.deviceId === row.deviceId,
          ownerLabel: row.owner,
          mine: network.self?.owner === row.owner,
        }));
  const orgSpace: OrgSpace | null =
    spaceId === null
      ? null
      : {
          id: spaceId,
          name: spaces.find((space) => space.space_id === spaceId)?.name ?? spaceId,
          health: healthy ? 'healthy' : 'unknown',
          writable: healthy,
        };
  const spaceOwner =
    spaceId === null
      ? null
      : (spaces.find((space) => space.space_id === spaceId)?.owner ?? null);
  const selfOwner = network?.self?.owner ?? null;
  const placedAgents =
    agents === null || selfOwner === null || selfOwner === ''
      ? agents
      : agents.map((agent) => ({ ...agent, mine: sameUser(agent.ownerLabel, selfOwner) }));
  const people = peopleFromMembers({
    members: members?.rows ?? null,
    spaceId: spaceId ?? '',
    spaceOwner,
    devices: rows,
    selfOwner,
    agents,
  });
  return {
    membersStatus,
    people,
    seatConflict: !spaceOwner && selfOwner?.trim() && members && !members.identityError
      ? members.rows.filter(row => sameUser(row.user, selfOwner)).length !== 1 : undefined,
    rosterScope: spaceId && spaceOwner && selfOwner && network?.self?.deviceId
      ? { spaceId, spaceOwner, selfOwner, deviceId: network.self.deviceId } : undefined,
    pendingRoster: members?.identityError === 'ROSTER_ROLLBACK' && spaceId && spaceOwner && selfOwner
      ? { spaceId, spaceOwner, selfOwner } : undefined,
    agents: placedAgents,
    machines,
    network: networkViewFor(org, network),
    acceptRequests,
    requestMailboxOpen: readRequestMailboxOpen(org, network),
    spaces: orgSpace === null ? [] : [orgSpace],
    files:
      spaceId === null || filesStatus === 'error'
        ? {}
        : { [spaceId]: nodes.map(fileEntry) },
    trash: {},
    filesStatus,
    config: null,
    routes: null,
    stats: null,
    updatedAt: clockNow(),
  };
}

export function createOrgLiveSource(client: OrgBackendClient, access?: MethodAccess): OrgDomainSource {
  return {
    initial: { ...UNWIRED_SNAPSHOT, status: 'loading' },
    managedAgents: createManagedAgents(client, access),
    agentListing: createAgentOrgListingApi(client, access),
    autoload: true,
    refusal: (method, target) => orgMethodRefusal(access, method, target),
    tabRefusal: (tab) => orgTabRefusal(access, tab),
    provides: orgTabProvided,
    createGateway(store: OrgStore): OrgGateway {
      const api = createOrgRequestApi(client);
      const orgfs = createOrgfsRequestApi(client);
      const spaceByOrg = new Map<string, string>();
      const agentsByOrg = new Map<string, readonly OrgAgentRecord[] | null>();
      const rosterAccess = createRosterAccess(agentsByOrg);
      const detailLoadGeneration = new Map<string, symbol>();
      const detailReadPending = new Map<string, symbol>();
      const confirmedPolicyByOrg = new Map<string, { accept: boolean; write: symbol | undefined }>();
      let listReadGeneration: symbol | undefined;
      let joinInFlight = false;
      type DetailRead = { detail: OrgDetail; policyWrite: symbol | undefined; temporary: boolean; network?: OrgNetworkResult | null };

      function beginDetailRead(orgId: string): symbol {
        const generation = Symbol();
        detailLoadGeneration.set(orgId, generation);
        return generation;
      }

      function confirmedDetail(orgId: string, read: DetailRead, previous: OrgDetail | undefined,
        listing: Pick<OrgDomainSnapshot, 'orgs' | 'leftOrgs'> = store.get()): OrgDetail {
        const denied = rosterAccess.deniedDetail(orgId, read, previous, listing);
        if (denied) {
          confirmedPolicyByOrg.delete(orgId);
          return denied;
        }
        const confirmed = confirmedPolicyByOrg.get(orgId);
        const write = confirmed?.write;
        const readValue = read.policyWrite === write ? read.detail.acceptRequests : null;
        const acceptRequests = readValue ?? confirmed?.accept ?? null;
        if (acceptRequests !== null) confirmedPolicyByOrg.set(orgId, { accept: acceptRequests, write });
        const enabledSinceRead = read.policyWrite !== write && confirmed?.accept === true;
        const requestMailboxOpen = enabledSinceRead ? null : read.detail.requestMailboxOpen;
        const same = previous && sameRosterScope(previous.rosterScope, read.detail.rosterScope)
          && (read.temporary || previous.people?.find(person => person.isMe)?.chatTargetId
            === read.detail.people?.find(person => person.isMe)?.chatTargetId);
        const rosterScope = same ? previous.rosterScope : read.detail.rosterScope && { ...read.detail.rosterScope };
        const previousRoster = same && read.temporary
          ? previous.identityIssue ? previous.previousRoster : previous.people ?? undefined
          : undefined;
        return { ...read.detail, acceptRequests, requestMailboxOpen, rosterScope, previousRoster };
      }

      /** 当前组织的只读明细；单项失败保持 null/空，由页面显示“状态未确认”。 */
      async function loadDetail(
        org: string,
        agents: readonly OrgAgentRecord[] | null,
        knownSpaceId?: string | null,
      ): Promise<DetailRead> {
        const policyWrite = confirmedPolicyByOrg.get(org)?.write;
        const spaceId = knownSpaceId === undefined ? spaceByOrg.get(org) ?? null : knownSpaceId;
        const [networkR, hostsR, spacesR, membersR, statusR, nodesR] =
          await Promise.allSettled([
            api.network(org),
            api.hosts(),
            orgfs.listSpaces(),
            spaceId === null ? Promise.resolve(null) : orgfs.members(spaceId),
            spaceId === null ? Promise.resolve(null) : orgfs.status(spaceId),
            spaceId === null ? Promise.resolve([]) : orgfs.listNodes(spaceId),
          ]);
        const healthy = statusR.status === 'fulfilled' && statusR.value !== null &&
          spacesR.status === 'fulfilled' && nodesR.status === 'fulfilled';
        const network = networkR.status === 'fulfilled' ? networkR.value : null;
        const membersValue = membersR.status === 'fulfilled' ? membersR.value : null;
        const membersMatchSpace = membersValue !== null && spaceId !== null
          && membersValue.rows.every((member) => member.spaceId === spaceId);
        const membersStatus: OrgDetail['membersStatus'] = membersValue !== null
          && membersValue.rows !== null
          && membersMatchSpace
          && membersValue.identityError === undefined
          ? 'ready' : 'error';
        const detail = detailFor(
          org,
          spaceId,
          network,
          hostsR.status === 'fulfilled' ? hostsR.value.hosts : [],
          spacesR.status === 'fulfilled' ? spacesR.value : [],
          membersValue,
          agents,
          nodesR.status === 'fulfilled' ? nodesR.value : [],
          nodesR.status === 'fulfilled' ? 'ready' : 'error',
          healthy,
          readAcceptRequests(org, network),
          membersStatus,
        );
        const code = membersR.status === 'fulfilled' ? membersR.value?.identityError : undefined;
        const identityIssue = membersR.status === 'rejected' ? identityFailure(membersR.reason)
          : code ? identityMessage(code)
          : !membersMatchSpace ? '未能确认成员所属空间。请刷新组织后重试。'
          : networkR.status === 'rejected' ? '未能读取组织设备信息。请检查网络后重试。'
          : spacesR.status === 'rejected' || !spaceId ? '未能读取组织目录。请刷新组织列表后重试。'
          : missingSeat(detail.people);
        const identityError = membersR.status === 'rejected' ? errorCode(membersR.reason) : code;
        return { detail: identityIssue ? { ...detail, identityIssue, identityError } : detail, network, policyWrite, temporary: temporaryRosterFailure(membersR) };
      }

      async function recheckRoster(orgId: string, pending: PendingRoster, signal: AbortSignal): Promise<OrgResult> {
        const stale: OrgResult = { kind: 'skipped', message: '' };
        const current = () => {
          const snapshot = store.get();
          const detail = snapshot.details[orgId];
          return !signal.aborted && snapshot.status === 'ready' && spaceByOrg.get(orgId) === pending.spaceId
            && (detail?.pendingRoster === pending || detail?.rosterScope === pending);
        };
        if (!current()) return stale;
        const generation = beginDetailRead(orgId);
        const [read] = await Promise.allSettled([orgfs.members(pending.spaceId)]);
        if (!current() || detailLoadGeneration.get(orgId) !== generation) return stale;
        const result = read.status === 'fulfilled' ? read.value : null;
        store.update(state => {
          const detail = state.details[orgId];
          const people = peopleFromMembers({
            members: result?.rows ?? null,
            spaceId: pending.spaceId,
            spaceOwner: pending.spaceOwner,
            selfOwner: pending.selfOwner,
            devices: (detail.machines ?? []).map(machine => ({ deviceId: machine.id, owner: machine.ownerLabel })),
            agents: detail.agents,
          });
          const next: OrgDetail = {
            ...detail,
            people,
            membersStatus: read.status === 'fulfilled' && result !== null && result.identityError === undefined && result.rows !== null
              && result.rows.every((member) => member.spaceId === pending.spaceId)
              ? 'ready' as const : 'error' as const,
            identityIssue: read.status === 'rejected' ? identityFailure(read.reason)
              : result === null || !result.rows.every((member) => member.spaceId === pending.spaceId)
                ? '未能确认成员所属空间。请刷新组织后重试.'
                : identityMessage(read.value.identityError),
            identityError: read.status === 'rejected' ? errorCode(read.reason) : read.value.identityError,
            pendingRoster: result?.identityError === 'ROSTER_ROLLBACK' ? pending : undefined,
          };
          const confirmed = confirmedDetail(orgId, {
            detail: next, temporary: temporaryRosterFailure(read), policyWrite: confirmedPolicyByOrg.get(orgId)?.write,
          }, detail);
          return rosterAccess.visible({ ...state, details: { ...state.details, [orgId]: confirmed } });
        });
        return { kind: 'ok', value: undefined };
      }

      let membershipRead: Promise<OrgResult> | undefined;
      let activeListRead: { readonly key: string | null; readonly promise: Promise<OrgResult> } | undefined;

      function invalidateMembershipCheck() {
        if (!membershipRead) return;
        membershipRead = undefined;
        listReadGeneration = undefined;
      }

      function refresh(orgId: string | null, options?: { readonly checkEmpty?: boolean; readonly listOnly?: boolean; readonly requireApplied?: boolean; readonly receipt?: OrgSummary; readonly shared?: boolean }): Promise<OrgResult> {
        if (!options?.checkEmpty || options.receipt) {
          const key = orgId ?? store.get().currentOrgId;
          if (options?.shared && activeListRead && activeListRead.key === key) return activeListRead.promise;
          if (!options?.shared) activeListRead = undefined;
          membershipRead = undefined;
          const read = readList(orgId, false, options?.listOnly, options?.receipt);
          if (options?.shared && !options?.receipt) {
            const tracked = read.finally(() => {
              if (activeListRead?.promise === tracked) activeListRead = undefined;
            });
            activeListRead = { key, promise: tracked };
            return options?.requireApplied ? tracked : tracked.then<OrgResult>(result => result.kind === 'skipped' ? { kind: 'ok', value: undefined } : result);
          }
          if (options?.requireApplied) return read;
          return read.then<OrgResult>(result => result.kind === 'skipped' ? { kind: 'ok', value: undefined } : result);
        }
        if (membershipRead) return membershipRead;
        const pending = readList(orgId, true).finally(() => {
          if (membershipRead === pending) membershipRead = undefined;
        });
        membershipRead = pending;
        return pending;
      }

      async function readList(orgId: string | null, checkEmpty: boolean, listOnly = false, receipt?: OrgSummary): Promise<OrgResult> {
        const refusal = orgMethodRefusal(access, 'refresh');
        if (refusal !== null) return { kind: 'unavailable', refusal };
        const before = store.get();
        if (checkEmpty && !needsMembershipCheck(before)) return { kind: 'skipped', message: '' };
        const stale: OrgResult = { kind: 'skipped', message: '' };
        const generation = Symbol();
        listReadGeneration = generation;
        if (!checkEmpty) {
          const targetBefore = orgId ?? before.currentOrgId;
          store.update((state) => {
            const detail = targetBefore === null ? undefined : state.details[targetBefore];
            return {
              ...state,
              status: 'loading',
              readError: null,
              ...(detail && targetBefore !== null
                ? { details: { ...state.details, [targetBefore]: { ...detail, membersStatus: 'loading' } } }
                : {}),
            };
          });
        }
        try {
          const { orgs: rows, leftOrgs } = await api.listOrgs();
          if (listReadGeneration !== generation) return stale;
          if (checkEmpty && rows.length === 0 && before.orgs?.length === 0) {
            if (leftOrgs.length !== before.leftOrgs?.length || leftOrgs.some((id, index) => id !== before.leftOrgs?.[index])) {
              store.update(state => ({ ...state, leftOrgs }));
            }
            return { kind: 'ok', value: undefined };
          }
          if (rows.some((row) => row.kind !== undefined && row.kind !== 'work')) {
            throw new OrgResultShapeError('kind');
          }
          const nextSpaceByOrg = new Map<string, string>();
          for (const row of rows) {
            if (row.spaceId !== null) nextSpaceByOrg.set(row.org, row.spaceId);
          }
          const orgs: OrgSummary[] = rows.map((row) => ({
            id: row.org,
            name: row.authority?.syncState === 'waiting-for-sync' ? '已授权，等待组织同步' : row.name ?? ORG_COPY.nameSyncing,
            ...(row.name === null ? { namePending: true } : {}),
            spaceId: row.spaceId,
            kind: 'work',
            role: roleOf(row.role),
            lifecycle: lifecycleOf(row.state),
            ...(row.state === 'legacy-active' ? { legacyActive: true } : {}),
            ownerLabel: null,
            authorityDevice: row.authorityDevice ?? null,
            ...(row.authority ? { authority: row.authority } : {}),
            deviceCount: row.devices,
            parentId: row.parent ?? null,
            tailnetId: row.tailnetId ?? null,
          }));
          const networkTargets = await client.targets({ kind: 'agent' }).catch(() => null);
          const sharedTargets = networkTargets?.targets ?? [];
          const agentOrgs: Record<string, string[]> = {};
          const nextAgentsByOrg = new Map<string, readonly OrgAgentRecord[] | null>();
          const directoryStatus: Record<string, 'ok' | 'partial' | 'unavailable'> = {};
          for (const row of sharedTargets) {
            if (row.agentId) agentOrgs[row.agentId] = [...(row.orgs ?? [])];
          }
          for (const org of orgs) {
            if (networkTargets !== null) {
              nextAgentsByOrg.set(org.id, sharedTargets.filter((row) => row.orgs?.includes(org.id) && row.agentId).map((row) => {
                const parts = row.targetUri.split(':');
                return {
                  id: row.agentId!,
                  name: row.displayName || row.targetUri,
                  ownerLabel: `user:${parts[1] ?? ''}`,
                  machineLabel: parts[2] ?? ORG_COPY.unknown,
                  runState: 'unknown' as const,
                  ...(row.status === 'online' || row.status === 'offline' ? { presence: row.status } : {}),
                  orgIds: [org.id],
                  chatTargetId: row.targetUri,
                };
              }));
              directoryStatus[org.id] = networkTargets.orgDirectoryStatus?.[org.id] ?? 'partial';
            } else {
              nextAgentsByOrg.set(org.id, null);
              directoryStatus[org.id] = 'unavailable';
            }
          }
          const listed = new Set(orgs.map((org) => org.id));
          const currentOrgId = rows.find((row) => row.current === true)?.org ?? orgs[0]?.id ?? null;
          const blocked = receipt && (orgId !== receipt.id || leftOrgs.includes(receipt.id) || !listedRequestOrg(orgs, receipt));
          const target = listOnly || blocked ? null : orgId ?? currentOrgId;
          let accepted: DetailRead | null = null;
          if (listReadGeneration === generation && target !== null && listed.has(target)) {
            const detailGeneration = beginDetailRead(target);
            const read = await loadDetail(
              target,
              nextAgentsByOrg.get(target) ?? null,
              nextSpaceByOrg.get(target) ?? null,
            );
            if (detailLoadGeneration.get(target) === detailGeneration) {
              accepted = read;
            }
          }
          if (listReadGeneration !== generation) return stale;
          spaceByOrg.clear();
          for (const [id, spaceId] of nextSpaceByOrg) spaceByOrg.set(id, spaceId);
          agentsByOrg.clear();
          for (const [id, agents] of nextAgentsByOrg) agentsByOrg.set(id, agents);
          const prior = store.get();
          const previous = new Map(prior.orgs?.map(org => [org.id, org]));
          const retained = new Set(orgs.filter(org => {
            const before = previous.get(org.id);
            if (before?.spaceId === org.spaceId && membershipRevoked(prior.details[org.id])) return true;
            return before && before.spaceId === org.spaceId && before.role === org.role
              && before.lifecycle === org.lifecycle && before.legacyActive === org.legacyActive
              && before.authority?.syncState === org.authority?.syncState;
          }).map(org => org.id));
          for (const id of detailLoadGeneration.keys()) {
            if (!retained.has(id) && !(accepted && id === target)) detailLoadGeneration.delete(id);
          }
          for (const id of confirmedPolicyByOrg.keys()) {
            if (!listed.has(id)) confirmedPolicyByOrg.delete(id);
          }
          store.update((state) => {
            const details = { ...state.details };
            for (const key of Object.keys(details)) if (!retained.has(key)) delete details[key];
            if (accepted !== null && target !== null) details[target] = confirmedDetail(target, accepted, details[target], { orgs, leftOrgs });
            return rosterAccess.visible({
              ...state,
              status: 'ready',
              readError: null,
              orgs,
              leftOrgs,
              agentOrgs: networkTargets !== null ? agentOrgs : null,
              orgAgentDirectory: Object.fromEntries(agentsByOrg),
              orgAgentDirectoryStatus: directoryStatus,
              currentOrgId,
              details,
            });
          });
          if (!checkEmpty && target !== null && accepted === null) return stale;
          return { kind: 'ok', value: undefined };
        } catch (error) {
          if (listReadGeneration !== generation) return stale;
          if (checkEmpty) return failed(error);
          const refused = methodRefusal(error);
          if (refused !== null) {
            const initialLoad = before.status === 'loading';
            store.update((state) => ({
              ...state,
              status: initialLoad ? 'unwired' : before.status,
              readError: before.readError,
            }));
            return { kind: 'unavailable', refusal: refused };
          }
          const reason = reasonFor(error);
          if (accessDenied(error)) {
            detailLoadGeneration.clear();
            spaceByOrg.clear();
            agentsByOrg.clear();
            confirmedPolicyByOrg.clear();
            store.update(() => ({ ...UNWIRED_SNAPSHOT, status: 'error', readError: reason }));
          } else {
            store.update((state) => ({ ...state, status: 'error', readError: reason }));
          }
          return withMessage(failed(error), ORG_COPY.refreshFailed(reason));
        }
      }

      /** 刷新后的列表中读回刚创建/加入的组织；读取失败时退回写动作返回的摘要。 */
      function listedOrg(fallback: OrgSummary): OrgSummary {
        return store.get().orgs?.find((org) => org.id === fallback.id) ?? fallback;
      }

      /** 写动作返回后的结果校验失败按 unknown 处理；预览过期统一 stale。 */
      function writeFailure(error: unknown): OrgResult<never> {
        if (isStale(error)) return staleFailure();
        if (unknownOutcome(error)) return unknownFailure(error, ORG_COPY.unknown);
        return failed(error);
      }

      async function applyRemoval(
        action: () => Promise<{ readonly phase: string; readonly complete: boolean }>,
        orgId: string,
        removesMember: boolean,
      ): Promise<OrgResult> {
        try {
          const outcome = await action();
          await refresh(orgId);
          if (outcome.complete) return { kind: 'ok', value: undefined };
          const memberStays = removesMember && outcome.phase === 'pending-authority';
          return {
            kind: 'submitted',
            message: `${memberStays ? ORG_COPY.removalUnfinished : ORG_COPY.submitted}（阶段：${outcome.phase}）。`,
            ...(memberStays ? { memberStays } : {}),
          };
        } catch (error) {
          return writeFailure(error);
        }
      }

      const requestActions = createOrgRequestActions({
        api,
        policyVersion: (orgId) => confirmedPolicyByOrg.get(orgId)?.write,
        canReadNetwork: (orgId) => accessRefusal(access, 'org.network', { org: orgId }) === null,
        commitPolicy(orgId, accept) {
          confirmedPolicyByOrg.set(orgId, { accept, write: Symbol() });
          store.update((state) => {
            const detail = state.details[orgId];
            if (!detail) return state;
            return {
              ...state,
              details: {
                ...state.details,
                [orgId]: { ...detail, acceptRequests: accept, ...(accept ? { requestMailboxOpen: null } : {}) },
              },
            };
          });
        },
        failed,
        unknownOutcome,
        unknownFailure,
        async requestOrg(receipt) {
          membershipRead = undefined;
          await readList(receipt.id, false, false, receipt);
          return resolveRequestOrg(store.get(), receipt);
        },
      });

      return {
        refresh,
        refreshShared: (orgId: string | null) => refresh(orgId, { shared: true }),
        ...requestActions,
        async verifyMembership(org, owner, isCurrent = () => true) {
          const refusal = orgMethodRefusal(access, 'verifyMembership');
          if (refusal) return { kind: 'unavailable', refusal };
          const denied = { kind: 'failed', message: '无法核对组织成员资格。' } as const;
          const request = 'requestedSpaceId' in org;
          const spaceId = request ? org.requestedSpaceId : org.spaceId;
          const id = request ? `group-${spaceId}` : org.id;
          if (!spaceId || !owner || (!request && (!org.role || org.legacyActive || org.lifecycle !== 'active'))) return denied;
          const before = store.get();
          const current = () => isCurrent() && sameMembershipSnapshot(before, store.get(), id)
            && orgMethodRefusal(access, 'verifyMembership', { orgId: id, spaceId }) === null;
          if (!current()) return denied;
          try {
            const listed = await api.listOrgs().catch(() => null);
            if (!listed) return { kind: 'failed', message: '读取组织列表失败，请稍后再次查询。' };
            if (!current() || listed.leftOrgs.includes(id)) return denied;
            const matches = listed.orgs.filter(row => row.org === id || row.spaceId === spaceId);
            const row = matches[0];
            if (matches.length !== 1 || row.org !== id || row.spaceId !== spaceId || row.state !== 'active' ||
                !roleOf(row.role) || (!request && row.role !== org.role) || (row.authority && row.authority.syncState !== 'ready')) return denied;
            const network = await api.network(id).catch(() => null);
            if (!current() || !network) return denied;
            const self = network.self;
            if (!self?.deviceId || !sameUser(owner, self.owner) || !network.orgs?.includes(id) ||
                network.unavailableOrgs?.some(item => item.org === id) || network.dataProblems?.some(item => item.org === id) ||
                network.paneStatus?.directory?.available === false) return denied;
            const devices = network.directory?.[id]?.filter(item => item.deviceId === self.deviceId);
            if (devices?.length !== 1 || !sameUser(owner, devices[0].owner)) return denied;
            const roster = await orgfs.members(spaceId, { verifySpace: true, isCurrent: current }).catch(() => null);
            if (!current() || !roster || roster.identityError !== undefined) return denied;
            const seats = roster.rows.filter(person => sameUser(owner, person.user));
            const uidRef = seats[0]?.uidRef;
            if (seats.length !== 1 || !isCanonicalUserUri(`user:${uidRef}`) ||
                roster.rows.filter(person => person.uidRef === uidRef).length !== 1) return denied;
            return { kind: 'ok', value: undefined };
          } catch (error) {
            return failed(error);
          }
        },
        async loadOrgDetail(orgId, recheck) {
          if (recheck && 'roster' in recheck) return recheckRoster(orgId, recheck.roster, recheck.signal);
          const stale: OrgResult = recheck?.requireApplied
            ? { kind: 'skipped', message: '' } : { kind: 'ok', value: undefined };
          const generation = beginDetailRead(orgId);
          detailReadPending.set(orgId, generation);
          store.update((state) => {
            const detail = state.details[orgId];
            return detail ? { ...state, details: { ...state.details, [orgId]: { ...detail, membersStatus: 'loading' } } } : state;
          });
          try {
            const read = await loadDetail(orgId, agentsByOrg.get(orgId) ?? null);
            if (detailLoadGeneration.get(orgId) !== generation) {
              if (detailReadPending.get(orgId) === generation) detailReadPending.delete(orgId);
              return stale;
            }
            if (detailReadPending.get(orgId) === generation) detailReadPending.delete(orgId);
            store.update((state) => rosterAccess.visible({
              ...state,
              details: { ...state.details, [orgId]: confirmedDetail(orgId, read, state.details[orgId]) },
            }));
            return { kind: 'ok', value: undefined };
          } catch (error) {
            if (detailLoadGeneration.get(orgId) !== generation) {
              if (detailReadPending.get(orgId) === generation) detailReadPending.delete(orgId);
              return stale;
            }
            if (detailReadPending.get(orgId) === generation) detailReadPending.delete(orgId);
            store.update((state) => {
              const detail = state.details[orgId];
              return detail
                ? { ...state, details: { ...state.details, [orgId]: { ...detail, membersStatus: 'error', identityIssue: identityFailure(error) } } }
                : state;
            });
            return withMessage(failed(error), ORG_COPY.refreshFailed(reasonFor(error)));
          }
        },
        isDetailReadPending(orgId) {
          return detailReadPending.has(orgId);
        },
        async createOrg(name, parent, requestedSpaceId) {
          invalidateMembershipCheck();
          const spaceId = requestedSpaceId ?? globalThis.crypto.randomUUID();
          let outcome: OrgCreateOutcome;
          try {
            outcome = await api.createOrg(name, spaceId, parent);
          } catch (error) {
            const repeat = createToRepeat(error);
            if (repeat !== null) return repeat;
            if (unknownOutcome(error) || errorCode(error) === 'ORG_ACTOR_TIMEOUT') {
              const read = await refresh(null);
              const listed = read.kind === 'ok' && store.get().orgs?.some((row) => row.spaceId === spaceId);
              return unknownFailure(error, listed ? ORG_COPY.createListed : ORG_COPY.createUnknown);
            }
            return failed(error);
          }
          await refresh(null);
          const org = listedOrg(outcome.org);
          const localOnly = outcome.tailnetInitialized === false &&
            outcome.published === null && outcome.devicePublished === null;
          if (!localOnly && (!outcome.published || !outcome.devicePublished)) {
            return { kind: 'failed', message: ORG_COPY.createNotPublished };
          }
          return { kind: 'ok', value: org };
        },
        async renameOrg(orgId, name) {
          try {
            const spaceId = spaceByOrg.get(orgId);
            if (spaceId === undefined) return { kind: 'failed', message: ORG_COPY.spaceUnknownReason, unknown: false };
            const renamed = await api.renameOrg(spaceId, name);
            const reread = await refresh(orgId);
            const org = store.get().orgs?.find((row) => row.id === orgId);
            if (reread.kind !== 'ok' || !org || org.name !== renamed.name) {
              return { kind: 'failed', message: ORG_COPY.renameRefreshUnknown, unknown: true };
            }
            return { kind: 'ok', value: org };
          } catch (error) {
            if (unknownOutcome(error)) return unknownFailure(error, ORG_COPY.renameUnknown);
            return failed(error);
          }
        },
        async configureAuthorities(orgId, change) {
          const unknown = '授权结果未确认，请刷新组织后核对。';
          try {
            await api.configureAuthorities(orgId, change);
            const reread = await refresh(orgId);
            const state = store.get().orgs?.find((row) => row.id === orgId)?.authority;
            if (reread.kind !== 'ok' || !state
              || (change.policy && state.policy !== change.policy)
              || (change.add && !state.authorities.includes(change.add))
              || (change.remove && state.authorities.includes(change.remove))) {
              return { kind: 'failed', message: unknown, unknown: true };
            }
            return { kind: 'ok', value: undefined };
          } catch (error) {
            return unknownOutcome(error) ? unknownFailure(error, unknown) : failed(error);
          }
        },
        async previewDelete(orgId) {
          try {
            const preview = await api.previewDelete(orgId);
            if (preview.phase === 'complete') await refresh(null);
            return { kind: 'ok', value: preview };
          } catch (error) {
            if (error instanceof ClientError && error.code === 'ORG_ALREADY_DELETED') {
              await refresh(null);
            }
            if (unknownOutcome(error)) return unknownFailure(error, ORG_COPY.unknown);
            return deleteFailure(error);
          }
        },
        async deleteOrg(orgId, operationId) {
          try {
            await api.confirmDelete(orgId, operationId);
          } catch (error) {
            await refresh(null);
            return deleteConfirmFailure(error);
          }
          await refresh(null);
          return { kind: 'ok', value: undefined };
        },
        async createInvite(orgId, verifyAccount) {
          try {
            return { kind: 'ok', value: await api.invite(orgId, verifyAccount) };
          } catch (error) {
            const code = errorCode(error);
            if (unknownOutcome(error) || code === 'ORG_ACTOR_TIMEOUT' || code === 'MEMBERSHIP_SIDECAR_TIMEOUT') {
              return unknownFailure(error, ORG_COPY.inviteUnknown);
            }
            return failed(error);
          }
        },
        async previewJoin(link) {
          try {
            return { kind: 'ok', value: await api.previewJoin(link) };
          } catch (error) {
            return failed(error);
          }
        },
        async confirmJoin(preview, onStep) {
          invalidateMembershipCheck();
          try {
            const outcome = await api.confirmJoin(preview);
            for (const step of outcome.steps) onStep(step);
            await refresh(outcome.org.id, { receipt: outcome.org });
            const listed = listedOrg(outcome.org);
            if (listed.spaceId === preview.spaceId) {
              return { kind: 'ok', value: { ...listed, name: preview.name } };
            }
            return { kind: 'failed', unknown: true, message: ORG_COPY.joinUnknown };
          } catch (error) {
            const code = errorCode(error);
            if ((code === 'INVITE_INVALID' || code === 'INVITE_WITHDRAWN') && !unknownOutcome(error)) {
              return failed(error);
            }
            const read = await refresh(null);
            const found = read.kind === 'ok' && store.get().orgs?.some((org) => org.spaceId === preview.spaceId);
            return unknownFailure(error, found
              ? '组织列表中已有该目录，请打开组织核对。未自动重试。'
              : ORG_COPY.joinUnknown);
          }
        },
        async joinByLink(link, onStep) {
          if (joinInFlight) return { kind: 'failed', message: '上一条加入请求仍在处理。请先核对组织列表。' };
          joinInFlight = true;
          try {
            invalidateMembershipCheck();
            const outcome = await api.join(link);
            for (const step of outcome.steps) onStep(step);
            await refresh(outcome.org.id, { receipt: outcome.org });
            return { kind: 'ok', value: listedRequestOrg(store.get().orgs, outcome.org) ?? outcome.org };
          } catch (error) {
            const code = errorCode(error);
            if (unknownOutcome(error) || code === 'ORG_ACTOR_TIMEOUT' || code === 'MEMBERSHIP_SIDECAR_TIMEOUT') {
              await refresh(null, { listOnly: true });
              return unknownFailure(error, ORG_COPY.joinUnknown);
            }
            return earlierRequest(code, error) ? { ...failed(error), earlierRequest: true } : failed(error);
          } finally {
            joinInFlight = false;
          }
        },
        async previewLeave(orgId) {
          try {
            return { kind: 'ok', value: await api.previewLeave(orgId) };
          } catch (error) {
            return writeFailure(error);
          }
        },
        async leaveOrg(orgId, operationId) {
          return applyRemoval(() => api.leave(orgId, operationId), orgId, false);
        },
        async previewRemoveMember(orgId, personId) {
          try {
            return { kind: 'ok', value: await api.previewRemove(orgId, personId) };
          } catch (error) {
            return writeFailure(error);
          }
        },
        async removeMember(orgId, personId, revision) {
          return applyRemoval(() => api.remove(orgId, personId, revision), orgId, true);
        },
      };
    },
  };
}
