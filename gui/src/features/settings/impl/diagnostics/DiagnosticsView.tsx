/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.8):
 * - Content only; the route wraps it in ShellPage 「运行诊断」 with a way back to the device page.
 */
import { Button, InfoTip, Notice } from '../../../../components/primitives';
import type { DiagnosticsActions, DiagnosticsViewModel } from './diagnostics-view-model';

export interface DiagnosticsViewProps {
  readonly model: DiagnosticsViewModel;
  readonly actions: DiagnosticsActions;
}

export function DiagnosticsView({ model, actions }: DiagnosticsViewProps) {
  const { service, snapshot, logs } = model;
  return (
    <div className="device-page">
      {service ? (
        <section className="device-block" aria-label="本机服务">
          <div className="device-block__header">
            <h2>本机服务</h2>
            <Button variant="text" size="compact" aria-label="刷新本机服务状态" disabled={service.kind === 'loading'} onClick={actions.onRefreshService}>刷新</Button>
          </div>
          <div aria-live="polite" aria-busy={service.kind === 'loading'}>
            {service.kind === 'loading' ? <p role="status">正在读取本机服务状态…</p> : null}
            {service.kind === 'ready' ? <p>{service.label}</p> : null}
            {service.kind === 'warning' ? <Notice tone="warning" title={service.title}>{service.hint}</Notice> : null}
          </div>
        </section>
      ) : null}
      {snapshot ? (
        <section className="device-block" aria-label="运行快照">
          <div className="device-block__header">
            <h2>运行快照</h2>
            <Button variant="text" size="compact" aria-label="刷新运行快照" disabled={snapshot.kind === 'loading'} onClick={actions.onRefreshSnapshot}>刷新</Button>
          </div>
          <div aria-live="polite" aria-busy={snapshot.kind === 'loading'}>
            {snapshot.kind === 'loading' ? <p role="status">正在读取运行诊断…</p> : null}
            {snapshot.kind === 'failed' || snapshot.kind === 'unknown' ? (
              <Notice tone="warning" title={snapshot.title}>未取得快照，请检查服务与访问权限后重试。</Notice>
            ) : null}
            {snapshot.kind === 'ready' ? (
              <dl className="device-facts">
                {snapshot.rows.map((row) => (
                  <div key={row.label}>
                    <dt>{row.label}</dt>
                    <dd>{row.value}</dd>
                  </div>
                ))}
              </dl>
            ) : null}
          </div>
        </section>
      ) : null}
      {logs ? (
        <section className="device-block" aria-label="日志事件摘要">
          <div className="device-block__header">
            <h2>日志事件摘要</h2>
            <Button variant="text" size="compact" aria-label="刷新日志事件摘要" disabled={logs.kind === 'loading'} onClick={actions.onRefreshLogs}>刷新</Button>
          </div>
          <div aria-live="polite" aria-busy={logs.kind === 'loading'}>
            {logs.kind === 'loading' ? <p role="status">正在读取日志摘要…</p> : null}
            {logs.kind === 'failed' || logs.kind === 'unknown' || logs.kind === 'expired' ? (
              <Notice tone="warning" title={logs.title}>{logs.text}</Notice>
            ) : null}
            {logs.kind === 'ready' ? (
              <>
                {logs.partial ? <Notice tone="warning" title="日志摘要不完整">{logs.partial}</Notice> : null}
                {logs.rows.length === 0 ? <p>本页没有可显示的安全事件摘要。</p> : (
                  <div className="device-table-scroll" role="region" aria-label="日志记录" tabIndex={0}>
                    <table className="device-table">
                      <thead>
                        <tr><th scope="col">时间</th><th scope="col">级别</th><th scope="col">组件</th><th scope="col">事件</th></tr>
                      </thead>
                      <tbody>
                        {logs.rows.map((row, index) => (
                          <tr key={index}>
                            <td><time dateTime={row.timestamp}>{row.time}</time></td>
                            <td>{row.level}</td>
                            <td>{row.component}</td>
                            <td>{row.event}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </>
            ) : null}
          </div>
          <div className="device-block__footer">
            <InfoTip label="日志摘要说明" content="仅含安全事件摘要，不含消息正文；按文件分页，非全局时间顺序。" />
            {logs.kind === 'ready' && logs.paged ? (
              <>
                <Button variant="text" disabled={!logs.canPrevious} onClick={actions.onPreviousPage}>上一页</Button>
                <span>{`第 ${logs.pageNumber} 页`}</span>
                <Button variant="text" disabled={!logs.canNext} onClick={actions.onNextPage}>下一页</Button>
              </>
            ) : null}
          </div>
        </section>
      ) : null}
    </div>
  );
}
