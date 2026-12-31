/**
 * OrgFS MethodSpec → 组织文件视图的适配层。
 *
 * 决策（org 全方法接线，2026-11-02）
 * - 只用生成 client；不新增传输 DTO、不解析 HTTP envelope。
 * - 只映射现有文件页真正渲染的字段；`modifiedAt`/`history` 等 daemon 没有在
 *   NodeInfo 中提供的字段返回空/未知，不按文件名或本地时钟猜。
 * - 文件页只读列表，适配器仅保留空间、节点、成员与状态读取。
 * - `orgfs.status` 结果（`space_id, synced, holders_online, content_pending,
 *   rejected_updates`）原样透传，只校验 `space_id`；界面目前不显示这些字段。
 * - 文件树始终请求 `orgfs.ls recursive:true`（#2495 起 daemon 支持），一次拿到
 *   全部可见后代；仍按 path 缩进渲染。
 */
import type { OrgfsRequestClient } from './backend';
import type {
  OrgfsLsResult,
  OrgfsMembersResult,
  OrgfsSpacesResult,
  OrgfsStatusResult,
} from '../../../../client/generated/types';
import { OrgResultShapeError } from './org-request-api';

type OrgfsNode = NonNullable<OrgfsLsResult['nodes']>[number];
type OrgfsSpace = NonNullable<OrgfsSpacesResult['spaces']>[number];
export type OrgfsNodeView = OrgfsNode;
export type OrgfsSpaceView = OrgfsSpace;

export interface OrgfsMemberView {
  readonly user: string;
  readonly spaceId: string;
  readonly uidRef?: string;
  readonly mode: 'ro' | 'rw';
  readonly addedBy: string;
  readonly addedAt: string;
}

export interface OrgfsRequestApi {
  listSpaces(): Promise<readonly OrgfsSpace[]>;
  listNodes(spaceId: string, path?: string): Promise<readonly OrgfsNode[]>;
  members(spaceId: string, options?: { readonly verifySpace: true; readonly isCurrent?: () => boolean }): Promise<{
    readonly rows: readonly OrgfsMemberView[];
    readonly identityError: OrgfsMembersResult['identityError'];
  }>;
  status(spaceId: string): Promise<OrgfsStatusResult>;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function bad(shape: string): OrgResultShapeError {
  return new OrgResultShapeError(shape);
}

function checkNode(value: unknown): OrgfsNode {
  if (
    !isRecord(value) ||
    typeof value.node_id !== 'string' ||
    typeof value.path !== 'string' ||
    typeof value.name !== 'string' ||
    (value.kind !== 'blob' && value.kind !== 'dir' && value.kind !== 'doc') ||
    typeof value.modified_by !== 'string' ||
    typeof value.space_id !== 'string' ||
    typeof value.uri !== 'string' ||
    typeof value.version !== 'string'
  ) {
    throw bad('node');
  }
  return value as OrgfsNode;
}

function checkNodes(result: OrgfsLsResult): readonly OrgfsNode[] {
  if (!isRecord(result) || !Array.isArray(result.nodes)) throw bad('nodes');
  return result.nodes.map(checkNode);
}

function checkSpace(value: unknown): OrgfsSpace {
  if (
    !isRecord(value) ||
    typeof value.space_id !== 'string' ||
    typeof value.name !== 'string' ||
    typeof value.owner !== 'string' ||
    typeof value.created_at !== 'string'
  ) {
    throw bad('space');
  }
  return value as OrgfsSpace;
}

export function createOrgfsRequestApi(client: OrgfsRequestClient): OrgfsRequestApi {
  return {
    async listSpaces() {
      const result = await client.orgfs.spaces({});
      if (!Array.isArray(result.spaces)) throw bad('spaces');
      return result.spaces.map(checkSpace);
    },
    async listNodes(spaceId, path) {
      return checkNodes(
        await client.orgfs.ls({
          spaceId,
          recursive: true,
          ...(path === undefined ? {} : { path }),
        }),
      );
    },
    async members(spaceId, options) {
      const result = await client.orgfs.members({ spaceId });
      if (options?.isCurrent?.() === false) return { rows: [], identityError: undefined };
      const identityError = result?.identityError;
      if (options?.verifySpace && identityError !== undefined) return { rows: [], identityError };
      if (!isRecord(result) || !Array.isArray(result.members)) throw bad('members');
        if (result.members.some(value => !isRecord(value) || value.space_id !== spaceId)) {
          if (identityError) return { rows: [], identityError };
          throw bad('member');
        }
      const rows = result.members.map((value): OrgfsMemberView => {
        if (
          !isRecord(value) ||
          (options?.verifySpace && value.space_id !== spaceId) ||
          typeof value.user !== 'string' ||
          typeof value.space_id !== 'string' ||
          (value.mode !== 'ro' && value.mode !== 'rw') ||
          typeof value.added_by !== 'string' ||
          typeof value.added_at !== 'string'
        ) {
          throw bad('member');
        }
        return {
          user: value.user,
          spaceId: value.space_id,
          ...(identityError === undefined && value.space_id === spaceId && 'uidRef' in value && typeof value.uidRef === 'string'
            ? { uidRef: value.uidRef } : {}),
          mode: value.mode,
          addedBy: value.added_by,
          addedAt: value.added_at,
        };
      });
      return { rows, identityError };
    },
    async status(spaceId) {
      const result = await client.orgfs.status({ spaceId });
      if (!isRecord(result) || typeof result.space_id !== 'string') throw bad('status');
      return result;
    },
  };
}
