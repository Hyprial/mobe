/**
 * Decision record (GUI rework F-d1, 2026-12-08): the page-to-module table is deleted; pages are owned by the
 * route modules under `app/routes`. Scope words of the retired pages are removed.
 */

export type DevModuleId =
  | 'dev-01'
  | 'dev-02'
  | 'dev-03'
  | 'dev-04'
  | 'dev-05'
  | 'dev-06';

export interface DevModuleDefinition {
  readonly id: DevModuleId;
  readonly name: string;
  readonly owner: DevModuleId;
  readonly scope: readonly string[];
}

export const DEV_MODULES: readonly DevModuleDefinition[] = [
  {
    id: 'dev-01',
    name: '账号',
    owner: 'dev-01',
    scope: ['账号', '登录'],
  },
  {
    id: 'dev-02',
    name: 'Agent 管理',
    owner: 'dev-02',
    scope: ['Agent 创建', 'Agent 列表', 'Agent 管理'],
  },
  {
    id: 'dev-03',
    name: '聊天与飞书',
    owner: 'dev-03',
    scope: ['聊天', 'Agent 聊天参考样例', '消息', '飞书渠道'],
  },
  {
    id: 'dev-04',
    name: '组织与成员',
    owner: 'dev-04',
    scope: ['组织', '邀请', '成员'],
  },
  {
    id: 'dev-05',
    name: '设备与拓扑',
    owner: 'dev-05',
    scope: ['本机设备', '设备恢复'],
  },
  {
    id: 'dev-06',
    name: '任务与 Routines',
    owner: 'dev-06',
    scope: ['PAC 任务', 'show', 'publish', 'Routines'],
  },
] as const;
