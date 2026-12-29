/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.8):
 * - Content only; the route wraps it in ShellPage 「服务更新与迁移记录」.
 * - A history entry tied to a step offers 「查看迁移步骤」, which moves focus to that step's row; moving focus is
 *   presentation, so it stays in the view.
 */
import type { ReactNode } from 'react';
import { Button, InfoTip, Notice, Select, Switch } from '../../../../components/primitives';
import type { AutoupdateModel, Problem, UpdatesActions, UpdatesViewModel } from './updates-view-model';

export interface UpdatesViewProps {
  readonly application?: boolean;
  readonly onReadHistory?: () => void;
  readonly model: UpdatesViewModel;
  readonly actions: UpdatesActions;
}

function Block({ title, busy, onRefresh, children }: {
  readonly title: string;
  readonly busy: boolean;
  readonly onRefresh: () => void;
  readonly children: ReactNode;
}) {
  return (
    <section className="device-block" aria-label={title}>
      <div className="device-block__header">
        <h2>{title}</h2>
        <Button variant="text" size="compact" aria-label={`刷新${title}`} disabled={busy} onClick={onRefresh}>刷新</Button>
      </div>
      <div aria-live="polite" aria-busy={busy}>{children}</div>
    </section>
  );
}

function ProblemNotice({ problem }: { readonly problem: Problem }) {
  return <Notice tone="warning" title={problem.title}>{problem.text}</Notice>;
}

function focusStep(anchor: string): void {
  const row = document.getElementById(anchor);
  row?.scrollIntoView?.({ block: 'nearest' });
  row?.focus();
}

function UpdatePreferences({ model, onConfigure }: {
  readonly model: Extract<AutoupdateModel, { kind: 'ready' }>;
  readonly onConfigure: UpdatesActions['onConfigure'];
}) {
  if (model.developer) return <p className="device-updates__hint">当前为开发者安装。请按原安装方式手动更新。</p>;
  const { preferences, write } = model;
  if (!preferences || !onConfigure) return null;
  const disabled = write === 'saving' || write === 'unknown';
  return (
    <div className="device-updates">
      <div className="device-updates__row">
        <label htmlFor="update-track">更新轨道</label>
        <Select
          id="update-track" aria-describedby="update-track-help"
          value={preferences.track}
          options={preferences.tracks.map((track) => ({ value: track, label: track }))}
          disabled={disabled}
          onValueChange={(next) => {
            const track = preferences.tracks.find((item) => item === next);
            if (track && track !== preferences.track) onConfigure({ track });
          }}
        />
      </div>
      <p id="update-track-help">共用此安装的所有配置目录都使用该轨道。下次升级生效，不会自动降级。</p>
      <div className="device-updates__row">
        <span>自动升级</span>
        <Switch label="自动升级" hideLabel checked={preferences.enabled} disabled={disabled}
          onChange={(enabled) => onConfigure({ enabled })} />
      </div>
      <p>仅影响当前配置目录的计划升级。</p>
      {write === 'saving' && <p role="status">正在保存…</p>}
      {write === 'recovery' && <Notice tone="warning" title="更新轨道未保存">
        请先从本机原入口打开 mobe 完成恢复，再重新选择轨道。
      </Notice>}
      {write === 'failed' && <Notice tone="warning" title="更新设置保存失败">请检查本机服务和操作权限后重试。</Notice>}
      {write === 'unknown' && <Notice tone="warning" title="保存结果未知">请刷新核对后再修改。</Notice>}
    </div>
  );
}

export function UpdatesView({ model, actions, application = false, onReadHistory }: UpdatesViewProps) {
  const { autoupdate, steps, history } = model;
  return (
    <div className="device-page">
      {autoupdate ? (
        <Block
          title="自动更新"
          busy={autoupdate.kind === 'loading' || (autoupdate.kind === 'ready' && autoupdate.write === 'saving')}
          onRefresh={actions.onRefreshAutoupdate}
        >
          {application && !actions.onConfigure ? <p className="device-updates__hint">更新轨道适用于当前安装。</p> : null}
          {autoupdate.kind === 'loading' ? <p role="status">正在读取…</p> : null}
          {autoupdate.kind === 'problem' ? <ProblemNotice problem={autoupdate.problem} /> : null}
          {autoupdate.kind === 'ready' ? (
            <>
              {application && model.version && <p>当前版本 {model.version}</p>}
              {application && model.versionUnavailable && <p>暂时无法确认当前版本，请刷新后再试。</p>}
              {application && model.check && actions.onCheck && (
                <div className="device-updates">
                  <Button size="sm" onClick={actions.onCheck}
                    disabled={model.check.kind === 'checking' || autoupdate.write === 'saving' || autoupdate.write === 'unknown'}>
                    {model.check.kind === 'failed' ? '重新检查' : '检查更新'}
                  </Button>
                  {model.check.kind === 'checking' && <p role="status">正在检查更新…</p>}
                  {model.check.kind === 'failed' && <Notice tone="warning" title="检查更新失败">
                    请检查网络和本机服务后重试。
                  </Notice>}
                  {model.check.kind === 'reopen' && <p>安装版本已变化，请重新打开 mobe 后核对。</p>}
                  {model.check.kind === 'current' && <p>已是最新版本</p>}
                  {model.check.kind === 'downgrade' && <p>当前版本高于所选轨道，保留当前版本。</p>}
                  {model.check.kind === 'upgrade' && <p>有可用更新 {model.check.version}。可以继续使用当前版本，稍后再查。</p>}
                </div>
              )}
              <UpdatePreferences model={autoupdate} onConfigure={actions.onConfigure} />
              <dl className="device-facts">
                {autoupdate.rows.map((row) => (
                  <div key={row.label}>
                    <dt>{row.label}</dt>
                    <dd>{row.value}</dd>
                  </div>
                ))}
              </dl>
              {autoupdate.warning ? <ProblemNotice problem={autoupdate.warning} /> : null}
            </>
          ) : null}
        </Block>
      ) : null}
      {!history && onReadHistory && (
        <section className="device-block" aria-label="版本记录">
          <h2>版本记录</h2>
          <Button size="sm" onClick={onReadHistory}>查看版本记录</Button>
        </section>
      )}
      {history ? (
        <Block title="版本记录" busy={history.kind === 'loading'} onRefresh={actions.onRefreshHistory}>
          {history.kind === 'loading' ? <p role="status">正在读取版本记录…</p> : null}
          {history.kind === 'problem' ? <ProblemNotice problem={history.problem} /> : null}
          {history.kind === 'ready' && history.rows.length === 0 ? <p>还没有版本记录。</p> : null}
          {history.kind === 'ready' && history.rows.length > 0 ? (
            <ul className="device-history" aria-label="版本记录列表">
              {history.rows.map((row, index) => (
                <li key={`${row.version}-${index}`} className="device-history__row">
                  <span className="device-history__version">{row.version}</span>
                  <span>{row.date}</span>
                  <span>{row.kind}</span>
                  {row.stepAnchor ? (
                    <Button variant="text" size="compact" onClick={() => focusStep(row.stepAnchor!)}>查看迁移步骤</Button>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}
        </Block>
      ) : null}
      {steps ? (
        <Block title="迁移记录" busy={steps.kind === 'loading'} onRefresh={actions.onRefreshSteps}>
          {steps.kind === 'loading' ? <p role="status">正在读取迁移记录…</p> : null}
          {steps.kind === 'problem' ? <ProblemNotice problem={steps.problem} /> : null}
          {steps.kind === 'ready' ? (
            <>
              {steps.rows.length === 0 ? <p>还没有迁移记录。</p> : (
                <div className="device-table-scroll">
                  <table className="device-table">
                    <thead>
                      <tr><th scope="col">迁移项</th><th scope="col">状态</th><th scope="col">尝试次数</th><th scope="col">记录时间</th><th scope="col">版本</th></tr>
                    </thead>
                    <tbody>
                      {steps.rows.map((step) => (
                        <tr key={step.key} id={step.anchor} tabIndex={-1}>
                          <th scope="row">{step.label}</th>
                          <td>{step.state}</td>
                          <td>{step.attempts}</td>
                          <td>{step.updatedAt}</td>
                          <td>{step.recordedIn ?? '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              <dl className="device-facts">
                <div><dt>旧启动配置文件数</dt><dd>{steps.legacyFiles}</dd></div>
                <div><dt>系统范围旧进程数</dt><dd>{steps.legacyProcesses}</dd></div>
              </dl>
              <InfoTip label="迁移记录说明" content="迁移完成不表示已更新到最新版本；旧进程数是系统范围观测值。" />
            </>
          ) : null}
        </Block>
      ) : null}
    </div>
  );
}
