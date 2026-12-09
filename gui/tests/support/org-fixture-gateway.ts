/**
 * 组织开发数据的动作实现（只供开发定位层与测试使用）。
 *
 * 所有结果都写在内存快照里，带可调的延迟，用来走通进行中、成功、失败、冲突、
 * 过期等界面状态。它不是后端：不发请求，不保存任何数据，刷新页面即恢复初始值。
 *
 * Test-owned organization fixtures (GUI rework F-d1, 2026-12-08, ruling Q6 = A): moved
 * verbatim from the retired `src/dev/org/` with import paths only. Nothing under `src/`
 * may import these files; they ship in no bundle. Delete or adapt them together with
 * the OrgGateway members when P3 removes them.
 */
import {
  JOIN_FAILURES,
  MACHINE_STATUS_LABELS,
  ORG_COPY,
  type LeavePreview,
  type MigrationTicket,
  type OrgDetail,
  type OrgDomainSnapshot,
  type OrgGateway,
  type OrgResult,
  type OrgStore,
  type OrgSummary,
  type RemovalPreview,
} from '../../src/features/org';
import { PLAN_FOR, joinedOrgDetail, newOrgDetail } from './org-fixture-data';

export interface FixtureGatewayOptions {
  /** 每个动作的基础延迟；测试传 0。 */
  readonly latencyMs?: number;
}

function pad(value: number): string {
  return String(value).padStart(2, '0');
}

function clock(): string {
  const now = new Date();
  return `${pad(now.getHours())}:${pad(now.getMinutes())}`;
}

export function createFixtureGateway(
  store: OrgStore,
  options: FixtureGatewayOptions = {},
): OrgGateway {
  const latency = options.latencyMs ?? 450;
  const wait = (factor = 1) =>
    new Promise<void>((resolve) => setTimeout(resolve, latency * factor));
  const later = (factor: number, task: () => void) => {
    setTimeout(task, Math.max(latency, 1) * factor);
  };
  let seq = 0;
  const staleOnce = new Set(['p-chen']);
  // 迁移中的迁入请求第一次取消没有送达，用来走通失败后重试。
  const cancelFailOnce = new Set(['mig-in-2']);
  const revisions = new Map<string, number>();
  const plans = new Map<string, MigrationTicket>();

  const snapshot = () => store.get();
  const update = (next: (current: OrgDomainSnapshot) => OrgDomainSnapshot) => store.update(next);
  const findOrg = (orgId: string) => snapshot().orgs?.find((org) => org.id === orgId) ?? null;
  const updateDetail = (orgId: string, next: (detail: OrgDetail) => OrgDetail) =>
    update((current) => {
      const detail = current.details[orgId];
      return detail ? { ...current, details: { ...current.details, [orgId]: next(detail) } } : current;
    });
  const addOrg = (summary: OrgSummary, detail: OrgDetail) =>
    update((current) => ({
      ...current,
      orgs: [...(current.orgs ?? []), summary],
      details: { ...current.details, [summary.id]: detail },
    }));
  const findMachine = (machineId: string) => {
    for (const detail of Object.values(snapshot().details)) {
      const found = detail.machines?.find((item) => item.id === machineId);
      if (found) return found;
    }
    return null;
  };
  const updateOutbound = (ticketId: string, next: (ticket: MigrationTicket) => MigrationTicket) =>
    update((current) => {
      const entry = Object.entries(current.outboundMigrations).find(([, ticket]) => ticket.id === ticketId);
      if (!entry) return current;
      return {
        ...current,
        outboundMigrations: { ...current.outboundMigrations, [entry[0]]: next(entry[1]) },
      };
    });
  const outbound = (ticketId: string) =>
    Object.values(snapshot().outboundMigrations).find((ticket) => ticket.id === ticketId) ?? null;

  function removalPreview(orgId: string, key: string, deviceHosts: readonly string[]): RemovalPreview {
    const org = findOrg(orgId);
    return {
      revision: revisions.get(key) ?? 7,
      devices: deviceHosts.length > 0 ? deviceHosts : ['（没有设备记录）'],
      tailnet: `${org?.name ?? orgId} 组织网络`,
      authority: org?.authorityDevice ? '这台电脑（authority）' : `${org?.ownerLabel ?? '所有者'} 的 authority 设备`,
      impact: '确认后先改组织文件，再撤销组织网络；待确认、待 authority 或网络失败都不等于已完成。',
    };
  }

  return {

    async createOrg(name) {
      await wait(2);
      if (snapshot().orgs?.some((org) => org.name === name)) {
        return { kind: 'failed', code: 'ORG_NAME_TAKEN', message: '组织名已被占用，请换一个名称。' };
      }
      const summary: OrgSummary = {
        id: `org-${name}`,
        name,
        kind: 'work',
        role: 'owner',
        lifecycle: 'active',
        ownerLabel: '我',
        authorityDevice: true,
        deviceCount: 1,
        parentId: null,
        tailnetId: null,
      };
      addOrg(summary, { ...newOrgDetail(), updatedAt: clock() });
      return { kind: 'ok', value: summary };
    },

    async previewDelete(orgId) {
      await wait();
      if (!findOrg(orgId)) {
        return { kind: 'failed', code: 'ORG_UNKNOWN', message: '组织不存在或已删除。' };
      }
      const detail = snapshot().details[orgId];
      const devices = (detail?.machines ?? []).map((machine) => machine.hostname);
      return {
        kind: 'ok',
        value: {
          operationId: `delete:${orgId}`,
          phase: 'pending-confirmation',
          devices,
          authority: devices[0] ?? null,
          irreversible: true,
        },
      };
    },

    async deleteOrg(orgId) {
      await wait(2);
      if (!findOrg(orgId)) {
        return { kind: 'failed', code: 'ORG_UNKNOWN', message: '组织不存在或已删除。' };
      }
      update((current) => {
        const { [orgId]: _removed, ...details } = current.details;
        return {
          ...current,
          orgs: current.orgs?.filter((org) => org.id !== orgId) ?? null,
          currentOrgId: current.currentOrgId === orgId ? null : current.currentOrgId,
          details,
        };
      });
      return { kind: 'ok', value: undefined };
    },



    async loadOrgDetail() {
      await wait();
      return { kind: 'ok', value: undefined };
    },

    async createInvite(orgId, account) {
      await wait(2);
      if (account?.includes('fail')) {
        return { kind: 'failed', message: '邀请服务没有响应，请稍后重试' };
      }
      seq += 1;
      const link = `https://invite.example.invalid/j/sim-${orgId.replace('org-', '')}-${seq}`;
      const expires = new Date(Date.now() + 3600_000);
      return {
        kind: 'ok',
        value: {
          link,
          joinCommand: `mobe org join '${link}'`,
          expiresAt: `${pad(expires.getHours())}:${pad(expires.getMinutes())}`,
          shortLink: seq % 2 === 1 ? `https://s.example.invalid/${seq}x7` : null,
        },
      };
    },


    async joinByLink(link, onStep) {
      const fail = (code: keyof typeof JOIN_FAILURES): OrgResult<OrgSummary> => ({
        kind: 'failed',
        code,
        message: JOIN_FAILURES[code].reason,
      });
      onStep('connect');
      await wait(2);
      if (link.includes('expired')) return fail('expired');
      if (link.includes('removed')) return fail('removed');
      onStep('join');
      await wait(2);
      if (link.includes('timeout')) return fail('timeout');
      onStep('register');
      await wait(2);
      onStep('peers');
      await wait(2);
      if (snapshot().orgs?.some((org) => org.id === 'org-partner-net')) {
        return { kind: 'skipped', message: '已在该组织中，不重复加入' };
      }
      const summary: OrgSummary = {
        id: 'org-partner-net',
        name: 'partner-net',
        kind: 'work',
        role: 'member',
        lifecycle: 'active',
        ownerLabel: '许沐',
        authorityDevice: false,
        deviceCount: null,
        parentId: null,
        tailnetId: null,
      };
      addOrg(summary, joinedOrgDetail());
      return { kind: 'ok', value: summary };
    },

    async refresh(orgId) {      await wait();
      update((current) => {
        const details = { ...current.details };
        for (const id of orgId ? [orgId] : Object.keys(details)) {
          if (details[id]) details[id] = { ...details[id], updatedAt: clock() };
        }
        // 目标方已在目标机器同意：源端刷新后看到“可以开始”。
        const outboundMigrations = Object.fromEntries(
          Object.entries(current.outboundMigrations).map(([agentId, ticket]) => [
            agentId,
            ticket.status === 'awaiting-target' ? { ...ticket, status: 'ready' as const } : ticket,
          ]),
        );
        return { ...current, details, outboundMigrations };
      });
      return { kind: 'ok', value: undefined };
    },


    async previewRemoveMember(orgId, personId) {
      await wait();
      const detail = snapshot().details[orgId];
      const target = detail?.people?.find((item) => item.id === personId);
      if (!target) return { kind: 'failed', message: '成员已不在组织中，请刷新' };
      const hosts = target.machineIds.map((id) => findMachine(id)?.hostname ?? id);
      // 确认前对方又接入了一台设备：新预览多出 chen-laptop，由界面对比两次预览标出。
      const extra = revisions.has(personId) ? ['chen-laptop'] : [];
      return { kind: 'ok', value: removalPreview(orgId, personId, [...hosts, ...extra]) };
    },

    async removeMember(orgId, personId, revision) {
      await wait(2);
      if (staleOnce.has(personId) || revision !== (revisions.get(personId) ?? 7)) {
        staleOnce.delete(personId);
        revisions.set(personId, (revisions.get(personId) ?? 7) + 1);
        return { kind: 'failed', code: 'stale', message: ORG_COPY.previewChanged };
      }
      later(6, () =>
        updateDetail(orgId, (detail) => ({
          ...detail,
          people: detail.people?.filter((item) => item.id !== personId) ?? null,
          updatedAt: clock(),
        })),
      );
      return { kind: 'submitted' };
    },

    async previewLeave(orgId) {
      await wait();
      const detail = snapshot().details[orgId];
      const me = detail?.people?.find((item) => item.isMe);
      const hosts = (me?.machineIds ?? []).map((id) => findMachine(id)?.hostname ?? id);
      const { revision, ...view } = removalPreview(orgId, `leave:${orgId}`, hosts);
      const value: LeavePreview = {
        ...view,
        impact: ORG_COPY.leaveImpact,
        operationId: `fixture-leave-${orgId}-${revision}`,
      };
      return { kind: 'ok', value };
    },

    async leaveOrg(orgId, operationId) {
      await wait(2);
      if (operationId !== `fixture-leave-${orgId}-${revisions.get(`leave:${orgId}`) ?? 7}`) {
        return { kind: 'failed', code: 'stale', message: ORG_COPY.previewChanged };
      }
      later(6, () =>
        update((current) => {
          const details = { ...current.details };
          delete details[orgId];
          const agentOrgs = current.agentOrgs
            ? Object.fromEntries(
                Object.entries(current.agentOrgs).map(([id, orgIds]) => [
                  id,
                  orgIds.filter((item) => item !== orgId),
                ]),
              )
            : null;
          const fallback = current.orgs?.find((org) => org.id !== orgId)?.id ?? null;
          return {
            ...current,
            orgs: current.orgs?.filter((org) => org.id !== orgId) ?? null,
            details,
            agentOrgs,
            currentOrgId: current.currentOrgId === orgId ? fallback : current.currentOrgId,
          };
        }),
      );
      return { kind: 'submitted' };
    },














    async joinAgentOrg(_agentId, orgId) {
      await wait();
      const org = findOrg(orgId);
      if (!org) return { kind: 'failed', message: '组织不存在' };
      return { kind: 'unavailable' };
    },

    async leaveAgentOrg(agentId, orgId) {
      await wait();
      const orgIds = snapshot().agentOrgs?.[agentId] ?? [];
      update((current) => ({
        ...current,
        agentOrgs: { ...(current.agentOrgs ?? {}), [agentId]: orgIds.filter((id) => id !== orgId) },
      }));
      updateDetail(orgId, (detail) => ({
        ...detail,
        agents: detail.agents?.filter((item) => item.id !== agentId) ?? null,
        updatedAt: clock(),
      }));
      return { kind: 'ok', value: undefined };
    },

    async checkMigration(_agentId, machineId) {
      await wait(2);
      const target = findMachine(machineId);
      if (!target) return { kind: 'failed', message: '目标机器已不在组织中，请刷新' };
      return {
        kind: 'ok',
        value: [
          { label: '目标机器属于你', ok: target.mine, detail: `主人 ${target.ownerLabel}` },
          {
            label: '目标机器在线',
            ok: target.status === 'online',
            detail:
              target.status === 'online'
                ? '在线'
                : `目标机器${MACHINE_STATUS_LABELS[target.status]}，等它在线后再试`,
          },
          { label: 'harness 已安装', ok: true, detail: 'codex · 与源机器版本一致' },
          { label: '磁盘空间', ok: true, detail: '可用 212 GB，需要约 1.3 GB' },
        ],
      };
    },

    async planMigration(agentId, machineId) {
      await wait(2);
      const target = findMachine(machineId);
      const record = Object.values(snapshot().details)
        .flatMap((detail) => detail.agents ?? [])
        .find((item) => item.id === agentId);
      // 每次新发起都是一张新的迁移单，编号不与已有迁移单重复。
      seq += 1;
      const ticketNo = `MT-2026-1030-${String(10 + seq).padStart(2, '0')}`;
      const plan = PLAN_FOR(agentId, record?.name ?? agentId, target?.hostname ?? machineId, ticketNo);
      plans.set(plan.id, plan);
      return { kind: 'ok', value: plan };
    },

    async submitMigration(ticketId) {
      await wait(2);
      const plan = plans.get(ticketId);
      if (!plan) return { kind: 'failed', message: '迁移单已失效，请重新发起' };
      update((current) => ({
        ...current,
        outboundMigrations: { ...current.outboundMigrations, [plan.agentId]: { ...plan, status: 'awaiting-target' } },
      }));
      return { kind: 'ok', value: undefined };
    },

    async startMigration(ticketId) {
      await wait(2);
      const ticket = outbound(ticketId);
      if (!ticket || ticket.status !== 'ready') {
        return { kind: 'failed', message: '目标方还没有同意，或迁移单状态已变化。请刷新。' };
      }
      updateOutbound(ticketId, (current) => ({
        ...current,
        status: 'running',
        rollbackAllowed: true,
        progress: {
          phase: '复制 Agent home',
          bytes: '0.3 / 1.2 GB',
          files: '820 / 3,412 个文件',
          rate: '38 MB/s',
          lastProgress: clock(),
        },
      }));
      later(10, () =>
        updateOutbound(ticketId, (current) =>
          current.status === 'running'
            ? {
                ...current,
                status: 'completed',
                rollbackAllowed: false,
                progress: { phase: '完成', bytes: '1.2 / 1.2 GB', files: '3,412 / 3,412 个文件', rate: '—', lastProgress: clock() },
              }
            : current,
        ),
      );
      return { kind: 'ok', value: undefined };
    },

    async cancelMigration(ticketId) {
      await wait();
      if (cancelFailOnce.has(ticketId)) {
        cancelFailOnce.delete(ticketId);
        return { kind: 'failed', message: '源机器暂时连不上，取消没有送达。可以稍后重试。' };
      }
      const inbound = snapshot().inboundMigrations?.find((ticket) => ticket.id === ticketId) ?? null;
      const ticket = inbound ?? outbound(ticketId);
      if (!ticket || ['completed', 'failed', 'cancelled', 'rejected'].includes(ticket.status)) {
        return { kind: 'failed', message: '迁移单状态已变化，请刷新。' };
      }
      const cancel = (current: MigrationTicket): MigrationTicket => ({
        ...current,
        status: 'cancelled',
        rollbackAllowed: false,
      });
      if (inbound) {
        update((current) => ({
          ...current,
          inboundMigrations:
            current.inboundMigrations?.map((item) => (item.id === ticketId ? cancel(item) : item)) ?? null,
        }));
      } else {
        updateOutbound(ticketId, cancel);
      }
      return { kind: 'ok', value: undefined };
    },

    async rollbackMigration(ticketId) {
      await wait(2);
      updateOutbound(ticketId, (current) => ({
        ...current,
        status: 'cancelled',
        rollbackAllowed: false,
        progress: current.progress ? { ...current.progress, phase: '已回滚', lastProgress: clock() } : undefined,
      }));
      return { kind: 'ok', value: undefined };
    },
  };
}
