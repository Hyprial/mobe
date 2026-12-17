/**
 * Decision record (GUI rework P4 layer C, 2026-12-09):
 * - Pure expanded-row detail view for one platform integration. All async reads
 *   (authorization status, active operations, identities) live in
 *   usePlatformsController; this view renders strictly from PlatformRowModel and
 *   omits controls whose optional actions are undefined.
 */
import { Button } from '../../../../components/primitives';
import type { AdapterIdentityRow } from '../../platform-integrations-api';
import { active } from '../../platform-integrations-view';
import type { PlatformRowModel, PlatformsActions } from '../platforms-view-model';
import { OperationProgress } from './OperationProgress';

export interface PlatformRowDetailProps {
  readonly id: string;
  readonly row: PlatformRowModel;
  readonly busy: string | null;
  readonly actions: PlatformsActions;
}

const KIND_LABELS: Record<AdapterIdentityRow['kind'], string> = {
  app: '应用',
  bot: '机器人',
  user: '用户',
};

const STANDING_LABELS: Record<AdapterIdentityRow['standing'], string> = {
  verified: '已核验',
  observed: '已采集',
};

function timeLabel(ms: number | null): string {
  return ms === null ? '—' : new Date(ms).toLocaleString('zh-CN', { hour12: false });
}

/** Inline expanded detail for an integration: authorization, runtime, identities, and removal. */
export function PlatformRowDetail({ id, row, busy, actions }: PlatformRowDetailProps) {
  const rowBusy = busy !== null || row.syncingIdentities;
  const authorizing = row.operation !== null && active(row.operation);
  const authorizeLabel = row.authorization.state === 'authorized' ? '重新授权' : '授权';
  const missing = row.authorization.missingCapabilities;
  const canRemove = actions.onPreviewRemove !== undefined && actions.onConfirmRemove !== undefined;

  return (
    <div id={id} className="platform-row__detail">
      <dl className="platform-row__facts">
        <div>
          <dt>App ID</dt>
          <dd>{row.authorization.appId ?? '—'}</dd>
        </div>
        <div>
          <dt>绑定 Agent</dt>
          <dd>{row.boundAgent ?? '未绑定'}</dd>
        </div>
        <div>
          <dt>实时连接</dt>
          <dd>{row.runtime}</dd>
        </div>
        <div>
          <dt>历史补读</dt>
          <dd>{row.history.label}</dd>
        </div>
      </dl>
      {row.history.hint && <p className="platforms-hint">{row.history.hint}</p>}

      <section className="platform-row__section" aria-labelledby={`authorization-${row.name}`}>
        <div className="platform-row__section-head">
          <h4 id={`authorization-${row.name}`}>授权</h4>
          <div className="platforms-inline-actions">
            {actions.onRefreshAuthorization && (
              <Button
                variant="text"
                size="sm"
                disabled={rowBusy || row.permissionRead === 'loading'}
                onClick={() => actions.onRefreshAuthorization?.(row.name)}
              >
                刷新权限
              </Button>
            )}
            {!authorizing && actions.onAuthorize && (
              <Button
                variant="secondary"
                size="sm"
                disabled={rowBusy || row.authorizationReadPending}
                onClick={() => actions.onAuthorize?.(row.name, authorizeLabel)}
              >
                {authorizeLabel}
              </Button>
            )}
          </div>
        </div>
        {row.permissionRead === 'failed' && (
          <p className="platforms-error" role="alert">权限读取失败。</p>
        )}
        {row.authorization.capabilities.length > 0 ? (
          <div className="platforms-permissions">
            <span className="platforms-hint">已授权</span>
            <ul aria-label="已授权权限">
              {row.authorization.capabilities.map((id) => <li key={id}>{id}</li>)}
            </ul>
          </div>
        ) : (
          <p className="platforms-hint">
            {row.authorization.state === 'unconfirmed' ? '权限状态未确认' : '暂无已授权权限'}
          </p>
        )}
        {missing.length > 0 && (
          <div className="platforms-permissions">
            <span className="platforms-error">缺少权限</span>
            <ul aria-label="缺少权限" className="platforms-error">
              {missing.map((id) => <li key={id}>{id}</li>)}
            </ul>
          </div>
        )}
        {row.operation && (
          <OperationProgress
            operation={row.operation}
            busy={rowBusy}
            onRefresh={actions.onPollAuthorization ? () => actions.onPollAuthorization?.(row.name) : undefined}
            onCancel={actions.onCancelOperation && row.operation.operationId
              ? () => actions.onCancelOperation?.(row.name)
              : undefined}
          />
        )}
      </section>

      <section className="platform-row__section" aria-labelledby={`runtime-${row.name}`}>
        <div className="platform-row__section-head">
          <h4 id={`runtime-${row.name}`}>运行：{row.runtime}</h4>
          {row.running
            ? actions.onStop && (
                <Button variant="secondary" size="sm" disabled={rowBusy} onClick={() => actions.onStop?.(row.name)}>
                  停止
                </Button>
              )
            : actions.onStart && (
                <Button variant="secondary" size="sm" disabled={rowBusy} onClick={() => actions.onStart?.(row.name)}>
                  启动
                </Button>
              )}
        </div>
        {row.error && <p className="platforms-error" role="alert">{row.error}</p>}
      </section>

      {row.identities.state !== 'absent' && (
        <section className="platform-row__section" aria-labelledby={`identities-${row.name}`}>
          <div className="platform-row__section-head">
            <h4 id={`identities-${row.name}`}>平台身份</h4>
            {actions.onSyncIdentities && (
              <Button
                variant="secondary"
                size="sm"
                disabled={rowBusy}
                loading={row.syncingIdentities}
                onClick={() => actions.onSyncIdentities?.(row.name)}
              >
                同步平台身份
              </Button>
            )}
          </div>
          {row.identitiesSummary && (
            <p className="platforms-hint">{row.identitiesSummary}</p>
          )}
          {row.identities.state === 'loading' && <p role="status">正在读取平台身份…</p>}
          {row.identities.state === 'error' && (
            <p className="platforms-error" role="alert">平台身份读取失败。</p>
          )}
          {row.identities.state === 'ready' && row.identities.rows.length === 0 && (
            <p className="platforms-hint">{row.identities.emptyMessage}</p>
          )}
          {row.identities.state === 'ready' && row.identities.rows.length > 0 && (
            <div className="platforms-identities__scroll">
              <table className="platforms-identities" aria-label="平台身份明细">
                <thead>
                  <tr>
                    <th>类型</th>
                    <th>显示名</th>
                    <th>平台 ID</th>
                    <th>记录状态</th>
                    <th>来源</th>
                    <th>最近发现</th>
                  </tr>
                </thead>
                <tbody>
                  {row.identities.rows.map((identity) => (
                    <tr key={`${identity.kind}:${identity.platformId}`}>
                      <td>{KIND_LABELS[identity.kind]}</td>
                      <td>{identity.displayName ?? '—'}</td>
                      <td><code>{identity.platformId}</code></td>
                      <td>{STANDING_LABELS[identity.standing]}</td>
                      <td>{identity.source}</td>
                      <td>{timeLabel(identity.lastSeenMs)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {canRemove && (
        <div className="platform-row__section">
          <div className="platform-row__section-head">
            <Button
              variant="danger"
              size="sm"
              disabled={rowBusy}
              onClick={() => actions.onPreviewRemove?.(row.name)}
            >
              删除接入
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
