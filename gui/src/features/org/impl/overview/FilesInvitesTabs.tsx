/*
 * Decision record (GUI rework P3 layer B, 2026-12-09; P3-plan §1.3 文件 / 邀请, owner #20, #23):
 * - Files is a read-only list: editing, new, move, delete, trash and restore are not part of the new page.
 * - Invitations offer only 生成邀请链接 to an owner. The pending and accepted lists wait for a daemon method and
 *   are not drawn; a member reads that only owners can invite.
 */
import { Button, ErrorState, ListRow } from '../../../../components/primitives';
import type { InviteModel, SpaceRow } from './org-overview-view-model';

export function FilesTab({ spaces, failed, onRefresh }: {
  readonly spaces: readonly SpaceRow[] | null;
  readonly failed: boolean;
  readonly onRefresh: () => void;
}) {
  if (failed || spaces === null) {
    return (
      <ErrorState
        title="文件列表读取失败"
        message="文件列表读取失败，无法判断是否为空；刷新后重试。"
        retryable
        retryLabel="刷新"
        onRetry={onRefresh}
      />
    );
  }
  if (spaces.length === 0) return <p className="org-overview__empty">还没有 OrgFS 空间。</p>;
  return (
    <ul className="org-overview__list">
      {spaces.map((space) => (
        <li key={space.path}>
          <ListRow title={space.path} meta={space.count} />
        </li>
      ))}
    </ul>
  );
}

export function InvitesTab({ invite, onGenerate }: {
  readonly invite: InviteModel;
  readonly onGenerate?: () => void;
}) {
  if (invite === 'owner-only' || !onGenerate) {
    return <p className="org-overview__empty">只有所有者可以邀请成员</p>;
  }
  return (
    <div className="org-overview__invite">
      <p className="org-overview__hint">生成一次性邀请链接，私发给对方；对方用它加入这个组织。</p>
      <Button variant="primary" onClick={onGenerate}>生成邀请链接</Button>
    </div>
  );
}
