/**
 * 组织模块文案（交互设计第 11 节）。
 *
 * 规则：未知、失败、空、忽略不共用一句话；成功句只在后端返回成功时使用；
 * 统一称“邀请链接”，动作统一称“加入”。
 */
import type { MachineStatus, MigrationStatus, OrgKind, OrgLifecycle, OrgRole, OrgTab, SyncState } from './types';

/** 中日韩文字与全角标点。 */
const CJK = /[\u2e80-\u9fff\uf900-\ufaff\ufe30-\ufe4f\uff00-\uffef]/;

function joinCjk(left: string, right: string): string {
  const head = left.endsWith(' ') ? left.slice(0, -1) : left;
  const tail = right.startsWith(' ') ? right.slice(1) : right;
  if (head === left && tail === right) return left + right;
  return CJK.test(head.slice(-1)) && CJK.test(tail.charAt(0)) ? head + tail : `${head} ${tail}`;
}

/**
 * 拼接带名字的中文句子：模板在插值两侧写空格，中文挨着中文时去掉，中文与英文、数字之间保留一个。
 * 例：“你和许沐没有共同组织。”“你和 Allen 没有共同组织。”
 */
export function zh(strings: TemplateStringsArray, ...values: readonly (string | number)[]): string {
  return values.reduce<string>(
    (sentence, value, index) => joinCjk(joinCjk(sentence, String(value)), strings[index + 1] ?? ''),
    strings[0] ?? '',
  );
}

export const ORG_COPY = {
  pageTitle: '组织',
  pageSubtitle: '组织是可选的，不加入也不影响聊天与 Agent 使用。',
  unknown: '状态未确认',
  nameSyncing: '名称同步中',
  orgUnknown: '组织状态未确认',
  noCurrentOrg: '未设置当前组织',
  processing: '处理中…',
  refresh: '刷新',
  loadingOrgs: '正在读取组织列表…',
  readFailedTitle: '组织列表读取失败',
  responseUnreadable: '响应格式无法识别。',
  httpFailed: (status: number) => `服务返回 HTTP ${status}。`,
  transportReasons: {
    network: '网络请求失败。',
    timeout: '请求超时。',
    aborted: '请求已中断。',
    'budget-exhausted': '请求耗时过长。',
    configuration: '请求配置有误。',
  },
  submitted: '已提交，等待处理',
  removalUnfinished: '移除还没有完成，对方暂时仍在组织里',
  currentOrg: '当前组织',
  setCurrent: '设为当前组织',
  switching: '切换中…',
  viewOrg: '查看组织',
  switcherLabel: '组织切换器',
  createOrg: '新建组织',
  joinOrg: '加入组织',
  pendingInvites: (count: number | null) =>
    count === null ? '待处理邀请' : `待处理邀请（${count}）`,
  currentChanged: (name: string) =>
    zh`当前组织已改为 ${name}。之后新建的 Agent 默认归入 ${name}；通信与运行中的 Agent 不受影响。`,
  askSetCurrent: (name: string) => zh`是否把 ${name} 设为当前组织？`,
  updatedAt: (time: string) => `更新于 ${time}`,
  noOrgsTitle: '还没有可用的组织。',
  joinByLink: '用邀请链接加入',
  memberVerification: '重新读取不能核验账号。请联系组织所有者核对入组记录。若只登记了设备，请在双方约定的新组织使用账号核验邀请。若新组织已开放申请，也可以用组织地址申请加入。',
  creatingWarning: '创建未完成',
  repair: '修复',
  inviteMember: '邀请成员',
  ownerAbilities: '你是所有者：可以邀请和移除成员，设置组织配置。',
  memberAbilities: '你是成员：可以查看成员、机器和组织文件。',
  roleUnknownAbilities: '角色状态未确认。',
  noOtherMembers: '还没有其他成员。',
  noAgents: '这个组织还没有 Agent。',
  sendMessage: '发消息',
  openInAgentPage: '在 Agent 页打开',
  removeMember: '移除成员',
  noMachines: '还没有机器记录',
  retryNow: '立即重试',
  thisComputer: '这台电脑',
  inboundRequests: '迁入请求',
  noInbound: '没有等待处理的迁入请求。',
  filesSecretHint: '组织成员都能读取这里的文件，不要存放秘密。',
  historyAnomaly: '状态未确认：历史记录异常，等待空间所有者修复',
  historyAnomalyReason: '该空间的历史记录异常，等待空间所有者修复后才能写入。',
  spaceUnknownReason: '该空间状态未确认，刷新后再操作。',
  noWriteReason: '你没有该空间的写权限。',
  statsScope: '只统计本机能看到的通信；没有数据不代表没有活动。',
  inviteSecretHint: '链接一小时内有效，只能使用一次。请私发给被邀请人。对方需要 mobe 0.5.7 或更新版本。',
  inviteVerified: '每台设备需要一条新邀请。请让对方登录后选择「用邀请链接加入」，粘贴链接。已有成员换设备时，组织需要核实原账号。请保持管理设备在线。',
  inviteWait: '等待组织核验这台设备',
  joinWaitingOwner: '正在加入，可能要等组织所有者的设备确认…',
  inviteEarlierRequest: '这台设备之前的加入申请仍在处理，约一分钟后会自动用新链接继续。',
  inviteProofSharing: '加入会向组织提供当前账号和设备证明。',
  invitePendingStopped: '已停止等待组织核验。加入请求可能仍在处理，请先核对组织列表。如果没有找到该组织，可以再次粘贴同一条邀请链接继续查询。',
  copied: '已复制',
  copyFailed: '复制失败，请手动选择文本',
  copyLink: '复制邀请链接',
  copyCommand: '复制加入命令',
  generateInvite: '生成邀请',
  generatingInvite: '正在生成邀请链接…',
  inviteFailed: (reason: string, code?: string) => {
    if (code === 'ORG_MAILBOX_LIMIT_REACHED') {
      return `邀请链接未生成：${reason}释放名额后再点「生成邀请链接」。`;
    }
    if (code === 'RATE_LIMITED') {
      return '邀请链接未生成：已达到数量限制。请等待一段时间，再点「生成邀请链接」。';
    }
    if (code === 'ORG_ACTION_NOT_AUTHORIZED') {
      return '邀请链接未生成：只有组织所有者能在组织的管理设备上生成。请换到管理设备，再点「生成邀请链接」，或联系所有者。';
    }
    if (code === 'IDENTITY_UNBOUND') {
      return '邀请链接未生成：请先登录，再点「生成邀请链接」。';
    }
    if (code === 'MEMBERSHIP_NOT_INITIALIZED') {
      return '邀请链接未生成：组织网络尚未就绪。请检查本机网络连接，确认管理设备在线。网络恢复后再点「生成邀请链接」。';
    }
    if (code === 'DAEMON_RESTORING') {
      return '邀请链接未生成：本机服务正在恢复。请等待恢复完成后再点「生成邀请链接」。';
    }
    if (code === 'DAEMON_UNAVAILABLE') {
      return '邀请链接未生成：无法连接本机服务。请确认 mobe 正在运行，连接恢复后再点「生成邀请链接」。';
    }
    if (code === 'HTTP_NOT_READY') {
      return '邀请链接未生成：邀请功能尚未就绪。请确认已登录，重新打开邀请页后再点「生成邀请链接」。';
    }
    return `邀请链接未生成：${reason}`;
  },
  orgAddressTitle: '组织地址',
  showOrgAddress: '显示组织地址',
  loadingOrgAddress: '正在获取组织地址…',
  orgAddressHint: '多人可以使用同一个组织地址。请只发给受邀人，让他们登录后在「加入或创建组织」中选择「申请加入」，粘贴地址。',
  orgAddressFailed: (reason: string) => `无法获取组织地址：${reason}`,
  orgAddressUnknown: '结果未知：组织地址读取未完成，请稍后再试。',
  requestJoin: '申请加入',
  requestJoining: '正在处理加入申请…',
  requestUnconfirmed: '当前成员资格待核实，暂不能切换组织。请核对组织列表和成员身份。',
  orgAddressLabel: '组织地址',
  requestPendingTitle: '申请已提交，等待组织处理',
  resumeRequest: '再次查询',
  requestFailed: (reason: string) => `申请未完成：${reason}`,
  requestUnknown: '结果未知：加入申请可能已生效。请点击「再次查询」确认。',
  invitationRequired: '这个组织暂时需要邀请才能加入',
  acceptRequests: '接受申请',
  acceptRequestsHint: '开启后，非成员持有组织地址也可申请加入，通过核验后自动加入。关闭后仅拒绝非成员的新申请，已有成员的新设备仍可自动加入。',
  acceptRequestsEnabled: '已开启',
  acceptRequestsDisabled: '已关闭',
  acceptRequestsUnknown: '状态未知',
  enableAcceptRequests: '开启接受申请',
  disableAcceptRequests: '关闭接受申请',
  requestPolicyFailed: (reason: string) => `接受申请设置未完成：${reason}`,
  requestPolicyUnknown: '结果未知：设置请求可能已生效，未自动重试；请刷新后核对当前状态。',
  createNotPublished: '组织已创建，但本机设备记录未发布，请刷新后重试。',
  createUnknown: '结果未知：创建请求可能已生效，未自动重试；请刷新组织列表确认。',
  createListed: '创建回执结果未知，未自动重试。组织已出现在列表中，无需再次创建。',
  createButton: '创建组织',
  newSubOrgButton: '新建子组织',
  createToRepeat: {
    saved: (button: string) => `组织已保存，但还没建完。请再点一次「${button}」，不要关闭这个窗口。`,
    unknown: (button: string) => `组织可能已经保存，但还不能确定。请再点一次「${button}」来确认，不会重复创建；不要关闭这个窗口。`,
  },
  policyObserved: (accept: boolean) => `设置回执结果未知，未自动重试。重新读取时，接受申请已${accept ? '开启' : '关闭'}。`,
  renameUnknown: '结果未知：改名请求可能已生效，未自动重试；请刷新组织列表确认。',
  renameRefreshUnknown: '改名已提交，但组织列表尚未确认新名称；请重新读取核对，不要重复提交。',
  removeUnknown: '结果未知：移出请求可能已生效，未自动重试；请刷新成员名册确认。',
  inviteUnknown: '结果未知：请求可能已经生成链接，但当前未收到可用链接。系统没有自动重试。',
  joinUnknown: '加入结果未知，请在组织列表中打开目标组织的名册，核对自己的账号和设备。刷新不会再次提交。',
  inviteOwnerOnly: '只有工作组织的所有者可以发出邀请。',
  claimImpact: '加入后，组织成员可以和你的 Agent 通信，前提是组织配置允许。',
  claiming: (name: string) => zh`正在加入 ${name}…`,
  joined: (name: string) => zh`已加入 ${name}`,
  claimFailed: (name: string, reason: string) => zh`未加入 ${name}：${reason}`,
  skipped: (reason: string) => `已跳过：${reason}`,
  noReceivedInvites: '没有待处理的邀请。',
  joinFailed: (reason: string) => `加入未完成：${reason}`,
  inviteLinkLabel: '邀请链接',
  join: '加入',
  joinSteps: ['连接邀请人', '加入组织', '注册设备', '连接成员'] as const,
  renameImpact: '改名后，成员的组织列表和切换器都会显示新名称。',
  structureEmpty: '还没有设置组织结构。',
  importTemplate: '从模板导入',
  startBlank: '从空白开始',
  edit: '编辑',
  openInEditor: '在编辑器中打开',
  validate: '校验',
  publishCandidate: '发布候选',
  candidatePublished: '已发布候选，等待采信',
  adopt: '采信',
  viewInTopology: '在拓扑中查看',
  viewInFiles: '在文件中查看',
  admissionRule:
    '双方至少共享一个允许通信的组织，才能互相通信。',
  leaveOrg: '离开组织',
  leaveImpact:
    '退出会永久删除这台设备上的这个组织的文件，不能恢复；需要的文件请先复制到别处。其他成员设备上的文件不受影响。只在这台设备上离开并记为已离开；tailnet 与成员席位都不变。确认后提交，不自动重试。',
  leaveImpactLabel: '离开影响',
  removalImpactLabel: '断连影响',
  leaveRejoinWarning: '目前退出后不能用这台设备重新加入，请先确认',
  removalRejoinWarning: '被移除的设备目前不能重新加入。',
  deleteOrg: '删除组织',
  authorityCannotLeave: '这台电脑是该组织的管理设备，不能直接离开组织。',
  typeNameToConfirm: (name: string) => `输入组织名“${name}”确认`,
  previewChanged: '预览已变化，请核对最新预览后再次确认。',
  noSharedOrg: (peer: string) => zh`你和 ${peer} 没有共同组织。`,
  policyDenied: (org: string) => zh`组织 ${org} 的通信设置不允许这条消息。`,
  observationNote: '观察期：本条已照常送达；进入强制期后，同类消息会被拒绝。原因：',
  refusalRetry: '修复后点下方“重试”重新发送；不会自动重发。',
  fixInvite: (peer: string) => zh`邀请 ${peer} 加入组织`,
  fixPolicy: (org: string) => zh`查看 ${org} 的通信权限`,
  inviteReminder: (count: number) => `你有 ${count} 条组织邀请`,
  inboundReminder: (count: number) => `有 ${count} 个迁入请求等待处理`,
  syncConfig: '同步组织配置',
  syncConfigPending: '正在请求组织配置候选…',
  syncConfigScope:
    '向相邻节点请求配置候选，候选只暂存在本机。',
  syncConfigCounts: (requested: number, responded: number, received: number, rejected: number) =>
    requested > 0
      ? `请求 ${requested} 个来源 · 应答 ${responded} · 接收 ${received} · 拒绝 ${rejected}`
      : `向相邻节点请求 · 应答 ${responded} · 接收 ${received} · 拒绝 ${rejected}`,
  syncConfigEmpty: '没有收到候选。',
  syncConfigOrgFs: (spaceId: string) => `来源：组织文件空间 ${spaceId}`,
  syncConfigDeprecated: (hint: string) => `来源目标已弃用：${hint}`,
  syncConfigUnknown: '结果未知：请求可能已发出，未自动重试。',
  syncConfigFailed: (reason: string) => `同步未完成：${reason}`,
  refreshFailed: (reason: string) => `读取组织列表未完成：${reason}`,
  deletePhase: (phase: string) => `daemon 报告阶段：${phase}`,
  deletePartial: (reason: string) =>
    `删除可能已部分执行（${reason}）。组织列表已刷新；如组织仍在列表中，再次删除并确认会继续完成，不要另建同名组织。`,
  deleteResume: (phase: string) => `上次删除尚未完成（阶段：${phase}）；确认会继续完成。`,
  deleteStale: '确认前删除状态已变化，组织列表已刷新；请核对重新读取的预览后再次确认。',
  deletePreviewReread: '预览已重新读取，请核对后再次确认。',
  deletePreviewRereadFailed: '重新读取预览未完成，请关闭对话框后重新打开再删除。',
} as const;

/** 删除组织专用的失败文案；未列出的码沿用 ORG_FAILURE_REASONS。 */
export const ORG_DELETE_REASONS: Readonly<Record<string, string>> = {
  AUTHORITY_REQUIRED:
    '只能在该组织的管理设备上删除组织。请在管理设备上打开组织设置删除，或在那台电脑上运行 mobe org delete。',
  OPERATION_CONFLICT: '请先删除它的子组织（从最下层开始），组织没有删除。daemon 说明：',
  ORG_ALREADY_DELETED: '该组织已经删除，组织列表已刷新；如果它仍在列表中，请在组织设置里离开该组织完成清理。',
  REVISION_CONFLICT: '组织网络名册在删除过程中变化了。',
};

export const ORG_FAILURE_REASONS: Readonly<Record<string, string>> = {
  INVALID_ARGUMENT: '请求参数不被接受。',
  DAEMON_NOT_READY: '组织网络尚未就绪。',
  ORG_NETWORK_ERROR: '组织网络请求失败。',
  ORG_SOURCE_UNREACHABLE: '选定的来源不可达。',
  ORG_SPACE_NOT_JOINED: '本机还没有加入组织配置空间。',
  ORG_ACTION_NOT_AUTHORIZED: '当前身份没有该组织的操作权限。',
  'ambiguous-space': '组织空间不唯一，请先修复。',
  'unknown-space': '组织或组织权限空间不存在。',
  unavailable: '组织服务暂时不可用。',
  DEVICE_RECORD_MISSING: '本机还没有设备密钥，请先登录。',
  DEVICE_ADDRESS_UNAVAILABLE: '组织网络地址尚未就绪，请稍后重试。',
  MEMBERSHIP_NOT_INITIALIZED: '组织网络尚未就绪。',
  MEMBERSHIP_STORE_INVALID: '组织网络状态无法读取。',
  MEMBERSHIP_SIDECAR_TIMEOUT: '组织网络响应超时。',
  AUTHORITY_REQUIRED: '只有组织的管理设备能生成邀请。',
  AUTHORITY_UNREACHABLE: '无法连接到组织权威设备。',
  BAD_REQUEST: '组织网络设置无效。',
  ORG_CELL_UNBOUND: '该旧组织未绑定组织单元，请先完成迁移后再操作。',
  ORG_ALREADY_DELETED: '该组织已在本机删除，无法继续操作。',
  ORG_ACTOR_TIMEOUT: '组织操作处理超时，结果未知；请刷新后核对状态，勿自动重试。',
  IDENTITY_CONFLICT: '当前部署的账号来源或本机身份不一致，请核对登录状态。',
  IDENTITY_UNBOUND: '当前账号未绑定到该部署，请先登录对应部署账号。',
  SERVICE_UNAVAILABLE: '申请服务暂时离线，请稍后再试。',
  ORG_MAILBOX_LIMIT_REACHED: '当前账号的邀请和申请信箱已达上限。请删除不再使用的组织，或等待空闲邀请信箱自动过期后再试。',
  ORG_REQUESTS_CLOSED: '该组织已关闭加入申请，请先在组织设置中开启「接受申请」。',
  RATE_LIMITED: '操作过于频繁，请稍后再试。',
};

/** SERVICE_UNAVAILABLE 的 phase 指明本机处理失败时使用；签发服务步骤仍用 ORG_FAILURE_REASONS。 */
export const ORG_LOCAL_PHASES: ReadonlySet<string> = new Set(['local-state', 'daemon']);
export const ORG_LOCAL_FAILURE = '本机处理邀请和申请信箱时失败。请重试，或在终端运行 mobe doctor 检查。';

/** 创建组织时 daemon 明确答复登录服务繁忙（leg=login-busy）的本地码与文案：登录仍有效，不提示重新登录。 */
export const LOGIN_SERVICE_BUSY = 'LOGIN_SERVICE_BUSY';
export const LOGIN_BUSY_FAILURE = '登录服务繁忙，请稍后再试';

/** 组织申请开关设置专用的失败文案；未列出的码沿用 ORG_FAILURE_REASONS。 */
export const ORG_POLICY_REASONS: Readonly<Record<string, string>> = {
  ORG_ACTION_NOT_AUTHORIZED: '当前身份没有修改「接受申请」开关的权限，请在管理设备上使用有权限的账号操作。',
  RATE_LIMITED: '切换过于频繁，请稍后再试。',
};

/** 通过组织地址申请加入（org.request）的契约错误码映射。 */
export const ORG_REQUEST_FAILURES: Readonly<
  Record<string, { readonly reason: string; readonly next: string }>
> = {
  INVALID_ARGUMENT: {
    reason: '组织地址无效或格式错误',
    next: '请确认粘贴的是完整的组织地址（以 mobe-org:v2: 开头）',
  },
  'invalid-argument': {
    reason: '组织地址无效或格式错误',
    next: '请确认粘贴的是完整的组织地址（以 mobe-org:v2: 开头）',
  },
  MEMBER_CONFLICT: {
    reason: '组织无法确认当前账号与原成员记录一致',
    next: '请核对登录账号，并联系组织所有者核实原成员身份。请勿在原设备上退出组织',
  },
  MEMBERSHIP_NOT_INITIALIZED: {
    reason: '本机组织网络尚未就绪',
    next: '请检查本机组织网络状态后再试',
  },
  MEMBERSHIP_SIDECAR_TIMEOUT: {
    reason: '组织网络响应超时',
    next: '请检查网络连接后稍后再试',
  },
  DEVICE_RECORD_MISSING: {
    reason: '本机还没有设备密钥',
    next: '请先完成账号登录与设备初始化',
  },
  AUTHORITY_PIN_MISMATCH: {
    reason: '组织权威身份与本机记录不一致',
    next: '请联系组织所有者核对组织地址',
  },
  AUTHORITY_UNREACHABLE: {
    reason: '无法连接到组织权威设备',
    next: '请等组织管理设备在线后再试',
  },
  FORWARDING_UNAVAILABLE: {
    reason: '本机组织网络转发尚未就绪',
    next: '请检查本机组织网络连接后再试',
  },
  'no-holder-online': {
    reason: '组织空间当前没有在线节点',
    next: '请等组织成员在线后再试',
  },
  'not-a-member': {
    reason: '尚未完成组织成员同步',
    next: '请联系组织所有者确认成员状态后再试',
  },
  'unknown-space': {
    reason: '找不到对应的组织空间',
    next: '请向组织所有者确认组织地址是否正确',
  },
  unavailable: {
    reason: '组织服务暂时离线',
    next: '请稍后再试',
  },
  ORG_ACTION_NOT_AUTHORIZED: {
    reason: '当前身份没有权限申请加入该组织',
    next: '请联系组织所有者确认账号权限',
  },
  IDENTITY_CONFLICT: {
    reason: '账号来源或本机身份与该组织地址不匹配',
    next: '请核对当前登录账号所属的部署与身份',
  },
  ORG_REQUESTS_CLOSED: {
    reason: '该组织已关闭加入申请',
    next: '请联系组织所有者开启「接受申请」或改用一次性邀请链接',
  },
  ORG_REQUEST_AUTHORITY_CHANGED: {
    reason: '该组织的权威设备已变更，旧地址已失效',
    next: '请向组织所有者获取最新的组织地址',
  },
  ORG_REQUEST_OWNER_UNSUPPORTED: {
    reason: '签名中的所有者名称无法表示为成员身份',
    next: '暂时无法按组织地址申请加入，请改用一次性邀请链接',
  },
  IDENTITY_UNBOUND: {
    reason: '当前账号未绑定到该组织地址所属的部署',
    next: '请先登录对应部署账号后再申请',
  },
  SERVICE_UNAVAILABLE: {
    reason: '申请邮箱服务暂时离线',
    next: '请稍后再试',
  },
  RATE_LIMITED: {
    reason: '申请过于频繁',
    next: '请在等待时间结束后再试',
  },
  REQUEST_EXPIRED: {
    reason: '加入申请或审批结果已过期',
    next: '请重新使用组织地址提交申请',
  },
  MEMBER_REVOKED: {
    reason: '当前设备的成员资格已被撤销',
    next: '如需重新加入，请联系组织所有者',
  },
  MEMBER_UNKNOWN: {
    reason: '加入该子组织需要先成为上级组织的成员',
    next: '请先加入上级组织后再申请',
  },
  ORG_ACTOR_TIMEOUT: {
    reason: '组织操作处理超时，结果未知',
    next: '请刷新组织列表核对状态，勿自动重试',
  },
};

export const ORG_TAB_LABELS: Readonly<Record<OrgTab, string>> = {
  overview: '概览',
  members: '成员',
  invites: '邀请',
  machines: '机器',
  topology: '拓扑',
  stats: '统计',
  files: '文件',
  settings: '设置',
};

export const ORG_KIND_LABELS: Readonly<Record<OrgKind, string>> = {
  work: '工作',
};

export const ORG_ROLE_LABELS: Readonly<Record<OrgRole, string>> = {
  owner: '所有者',
  member: '成员',
};

export const ORG_LIFECYCLE_LABELS: Readonly<Record<OrgLifecycle, string>> = {
  active: '正常',
  creating: '创建未完成',
  partial: '创建未完成',
  'sync-problem': '同步异常',
  unknown: '状态未确认',
};

export const SYNC_LABELS: Readonly<Record<SyncState, string>> = {
  synced: '已同步',
  syncing: '同步中',
  unknown: '状态未确认',
};

export const MACHINE_STATUS_LABELS: Readonly<Record<MachineStatus, string>> = {
  online: '在线',
  unknown: '状态未知',
  syncing: '同步中',
  offline: '离线',
  dormant: '休眠',
};

export const MIGRATION_STATUS_LABELS: Readonly<Record<MigrationStatus, string>> = {
  'awaiting-target': '等待目标方同意',
  verifying: '待验证',
  'plan-conflict': '计划冲突',
  ready: '可以开始',
  rejected: '已拒绝',
  running: '迁移中',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
};

/** 用邀请链接加入的失败原因与下一步（P06 异常表）。 */
export const JOIN_FAILURES: Readonly<
  Record<string, { readonly reason: string; readonly next: string; readonly retry: boolean }>
> = {
  expired: { reason: '邀请已过期（1 小时）', next: '请邀请人重新生成邀请链接', retry: false },
  used: { reason: '邀请已被使用', next: '请邀请人重新生成邀请链接', retry: false },
  invalid: { reason: '邀请无效或格式错误', next: '请邀请人重新生成邀请链接', retry: false },
  version: { reason: '邀请版本过旧', next: '请邀请人重新生成新版邀请链接', retry: false },
  removed: { reason: '你已被移出该组织', next: '如需加入，请联系组织所有者', retry: false },
  timeout: { reason: '超时', next: '可以重试', retry: true },
  INVITE_EXPIRED: {
    reason: '邀请已过期（1 小时）',
    next: '如果刚换了新链接，请再粘贴一次。否则请邀请人重新生成邀请链接',
    retry: false,
  },
  MEMBER_CONFLICT: {
    reason: '组织拒绝加入，当前账号或设备与成员记录冲突。',
    next: '请核对原账号，并联系组织所有者。若刚退出，这台设备目前不能重新加入。',
    retry: false,
  },
  IDENTITY_UNBOUND: {
    reason: '需要先登录才能核验这台设备',
    next: '请登录邀请对应的账号。已有成员请使用原账号',
    retry: false,
  },
  INVITE_SUPERSEDED: { reason: '已改用新的邀请链接', next: '', retry: false },
  ORG_REQUESTS_CLOSED: {
    reason: '该邀请的核验通道已关闭',
    next: '请联系邀请人核实链接是否仍然有效',
    retry: false,
  },
  ORG_REQUEST_AUTHORITY_CHANGED: {
    reason: '组织的管理设备已变更',
    next: '请向组织所有者索取新邀请',
    retry: false,
  },
  ORG_REQUEST_OWNER_UNSUPPORTED: {
    reason: '当前账号无法登记为组织成员',
    next: '请联系组织所有者核对账号信息',
    retry: false,
  },
  MEMBER_REVOKED: { ...ORG_REQUEST_FAILURES.MEMBER_REVOKED, retry: false },
  MEMBER_UNKNOWN: {
    reason: ORG_REQUEST_FAILURES.MEMBER_UNKNOWN.reason,
    next: '请先加入上级组织后再接受邀请',
    retry: false,
  },
  IDENTITY_CONFLICT: {
    reason: '当前账号或设备与邀请不匹配',
    next: '请核对登录账号。已有成员请使用原账号',
    retry: false,
  },
  RATE_LIMITED: {
    reason: '核验邀请过于频繁',
    next: '请稍后再试',
    retry: false,
  },
  INVITE_CONSUMED: {
    reason: '一次性邀请已被使用',
    next: '如果刚换了新链接，请再粘贴一次。否则请邀请人重新生成邀请链接',
    retry: false,
  },
  INVITE_WITHDRAWN: {
    reason: '这条邀请的设备批准已撤回',
    next: '如果刚换了新链接，请再粘贴一次。否则请让组织所有者重新生成邀请链接',
    retry: false,
  },
  INVITE_INVALID: {
    reason: '无法核对邀请，链接可能无效，也可能是账号或设备与原记录冲突。',
    next: '如果刚换了新链接，请再粘贴一次。否则请核对账号并联系所有者。',
    retry: false,
  },
  INVITE_MALFORMED: {
    reason: '邀请无效或格式错误',
    next: '请确认粘贴的是完整邀请链接或加入命令',
    retry: false,
  },
  INVITE_VERSION_UNSUPPORTED: {
    reason: '邀请版本过旧',
    next: '请邀请人重新生成新版邀请链接',
    retry: false,
  },
  INVITE_DIGEST_MISMATCH: {
    reason: '邀请内容校验失败',
    next: '请邀请人重新生成邀请链接',
    retry: false,
  },
  AUTHORITY_PIN_MISMATCH: {
    reason: '邀请的组织网络与本机记录不一致',
    next: '请联系组织所有者核对组织网络',
    retry: false,
  },
  FORWARDING_UNAVAILABLE: {
    reason: '组织网络未就绪',
    next: '检查本机组织网络连接后重试',
    retry: true,
  },
  MEMBERSHIP_NOT_INITIALIZED: {
    reason: '组织网络未就绪',
    next: '检查本机组织网络连接后重试',
    retry: true,
  },
  'no-holder-online': {
    reason: '组织空间暂时没有在线节点',
    next: '等邀请人或其它成员在线后重试',
    retry: true,
  },
  'not-a-member': {
    reason: '尚未成为组织成员',
    next: '等邀请人完成成员同步后重试',
    retry: true,
  },
};

export const JOIN_NOT_INVITED_FAILURE = {
  reason: '等待组织所有者确认超时。',
  next: '先在这里用同一条邀请再试一次；如果提示邀请已经用过，请向所有者要一条新邀请，并改用新的数据目录：MOBE_HOME=<新目录> mobe login && MOBE_HOME=<新目录> mobe org join -',
} as const;

export const JOIN_HOLDER_NOT_READY_FAILURE = {
  reason: '对方设备还没准备好',
  next: '请稍等一会儿再试',
  retry: true,
} as const;
