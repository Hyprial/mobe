/**
 * Decision record (GUI rework P4 layer C, 2026-12-09):
 * - Pure content view for the "平台接入" sub-page inside ShellPage. Receives
 *   only { model, actions }, draws no page heading or back button, and never
 *   imports client, capabilities, or data hooks.
 * - Uses useShellLayout().compact for single-line row truncation at phone
 *   widths instead of component-local media-query breakpoints.
 */
import { useId } from 'react';
import {
  Button,
  Dialog,
  EmptyState,
  ErrorState,
  Icon,
  LoadingState,
  Notice,
  TruncatedText,
  cx,
} from '../../../../components/primitives';
import { useShellLayout } from '../../../../components/shell';
import type { PlatformsActions, PlatformsViewModel } from '../platforms-view-model';
import { AddPlatformDialog } from './AddPlatformDialog';
import { PlatformRowDetail } from './PlatformRowDetail';
import './platforms.css';

export interface PlatformsViewProps {
  readonly model: PlatformsViewModel;
  readonly actions: PlatformsActions;
}

/** Platform integrations list, expandable row details, and add/remove dialogs. */
export function PlatformsView({ model, actions }: PlatformsViewProps) {
  const { compact } = useShellLayout();
  const detailIds = useId();

  if (model.absent) return null;

  const removeDialog = model.removeDialog;

  return (
    <div className={cx('platforms-view', compact && 'platforms-view--compact')}>
      {model.notice && <Notice tone={model.notice.tone}>{model.notice.text}</Notice>}

      {model.status === 'loading' && <LoadingState title="正在读取平台接入" />}
      {model.status === 'error' && <ErrorState message="平台接入读取失败，请刷新后重试。" />}
      {model.status === 'empty' && <EmptyState title="暂无平台接入" />}
      {model.status === 'ready' && (
        <ul className="platforms-list" aria-label="平台接入列表">
          {model.rows.map((row, index) => (
            <li key={`${row.provider}:${row.name}`} className="platform-row">
              <button
                type="button"
                className="platform-row__trigger disclosure-trigger"
                aria-expanded={row.expanded}
                aria-controls={`${detailIds}-${index}`}
                onClick={() => actions.onToggle(row.name)}
              >
                <span className="platform-row__main">
                  <TruncatedText className="platform-row__title">{row.title}</TruncatedText>
                  <TruncatedText className="platform-row__subtitle">{row.subtitle}</TruncatedText>
                </span>
                <span className="platform-row__end">
                  <span className={cx('platform-row__runtime', row.available && 'platform-row__runtime--available')}>
                    {row.runtime}
                  </span>
                  <Icon name={row.expanded ? 'caret-down' : 'caret-right'} size="sm" />
                </span>
              </button>
              {row.expanded && (
                <PlatformRowDetail id={`${detailIds}-${index}`} row={row} busy={model.busy} actions={actions} />
              )}
            </li>
          ))}
        </ul>
      )}

      <div className="platforms-footer">
        <div className="platforms-footer__primary">
          {actions.onOpenAdd && (
            <Button variant="primary" disabled={model.busy !== null} onClick={actions.onOpenAdd}>
              添加平台接入
            </Button>
          )}
          <Button variant="secondary" disabled={model.busy !== null} onClick={actions.onRefresh}>
            刷新
          </Button>
        </div>
        {model.showReloadConfig && (
          <Button
            variant="text"
            title="重新读取本机全部平台接入配置"
            disabled={model.busy !== null}
            onClick={actions.onReloadConfig}
          >
            重新加载全部配置
          </Button>
        )}
      </div>

      <AddPlatformDialog dialog={model.addDialog} busy={model.busy} actions={actions} />

      <Dialog
        open={removeDialog !== null}
        title="删除平台接入"
        description="请核对本次删除范围；运行中的平台接入需要先停止。"
        onClose={actions.onCloseDialog}
        actions={[
          {
            label: '取消',
            variant: 'secondary',
            disabled: removeDialog?.submitting,
            onClick: actions.onCloseDialog,
          },
          {
            label: '确认删除',
            variant: 'danger',
            loading: removeDialog?.submitting,
            disabled: !removeDialog || removeDialog.submitted || removeDialog.preview.processRunning === true,
            onClick: () => actions.onConfirmRemove?.(),
          },
        ]}
      >
        {removeDialog && (
          <div className="platforms-remove-body">
            <p>{removeDialog.providerLabel} · {removeDialog.preview.name}</p>
            <p>绑定 Agent：{removeDialog.preview.boundAgent ?? '未绑定'}</p>
            <p>删除只移除本机配置，保留 Agent、其 cell 绑定与平台上的应用。</p>
            {removeDialog.preview.routes && (
              <p>同时移除消息路由：{removeDialog.preview.routes.length ? removeDialog.preview.routes.join('、') : '无'}</p>
            )}
            {removeDialog.preview.credentialRemoved === true && <p>同时删除此接入专用的凭据。</p>}
            {removeDialog.preview.credentialRemoved === false && <p>共享或外部引用的接入凭据将保留。</p>}
            <p>运行状态：{removeDialog.preview.online ? '在线' : removeDialog.preview.processRunning ? '进程运行中' : '已停止'}</p>
            {removeDialog.preview.processRunning && <p role="alert">请先停止该平台接入。</p>}
            {removeDialog.error && <p className="platforms-error" role="alert">{removeDialog.error}</p>}
          </div>
        )}
      </Dialog>
    </div>
  );
}
