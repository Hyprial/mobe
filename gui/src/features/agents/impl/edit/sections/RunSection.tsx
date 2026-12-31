/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.4, owner decisions #10, #12):
 * - 运行 holds what only this machine uses and is never written into the cell.
 * - The working directory is typed when creating, or while an owned stopped local Agent is being prepared to start.
 * - The credential row names the shared gateway account; it links to the device page only when that page is
 *   reachable, and its label is 「网关账号」 so it never collides with the shell's 「设备」 control.
 * - 「创建后立即启动」 appears only while creating a draft that has a harness member.
 */
import { useId } from 'react';
import { Button, Field, Switch } from '../../../../../components/primitives';
import type { AgentEditActions, AgentEditViewModel } from '../agent-edit-view-model';

export interface RunSectionProps {
  readonly run: AgentEditViewModel['run'];
  readonly actions: Pick<AgentEditActions, 'onCwd' | 'onStartAfterCreate' | 'onOpenDevice'>;
}

export function RunSection({ run, actions }: RunSectionProps) {
  const id = useId();
  return (
    <div className="agent-edit__section">
      <p className="agent-edit__lead">只在这台机器上生效的设置，不写进 cell。</p>
      <section className="agent-edit__group" aria-labelledby={`${id}-local`}>
        <h2 id={`${id}-local`} className="agent-edit__group-title">本机运行</h2>
        {run.cwdVisible && run.cwdEditable ? (
          <Field label="工作目录" htmlFor={`${id}-cwd`}>
            <input
              id={`${id}-cwd`}
              type="text"
              value={run.cwd}
              placeholder="留空则由 daemon 自动创建"
              autoComplete="off"
              readOnly={!actions.onCwd}
              onChange={(event) => actions.onCwd?.(event.target.value)}
            />
          </Field>
        ) : null}
        <dl className="agent-edit__facts">
          {run.cwdVisible && !run.cwdEditable ? (
            <div>
              <dt>工作目录</dt>
              <dd className="agent-edit__mono">{run.cwd || '—'}</dd>
            </div>
          ) : null}
          {run.cwdVisible && !run.cwdEditable && run.runState?.startsWith('运行中') ? (
            <div role="status">
              Agent 运行中，工作目录只读。请先停止 Agent 后再修改。
            </div>
          ) : null}
          <div>
            <dt>凭据</dt>
            <dd>
              {actions.onOpenDevice ? (
                <Button variant="text" size="compact" onClick={actions.onOpenDevice}>网关账号（所有 Agent 共用）</Button>
              ) : (
                '网关账号（所有 Agent 共用）'
              )}
            </dd>
          </div>
          {run.runState !== null ? (
            <div>
              <dt>状态</dt>
              <dd>{run.runState}</dd>
            </div>
          ) : null}
          {run.cwdVisible && run.sessionRef ? (
            <div>
              <dt>会话</dt>
              <dd className="agent-edit__mono">恢复现有会话 · {run.sessionRef}</dd>
            </div>
          ) : null}
        </dl>
        {run.startAfterCreate !== null && actions.onStartAfterCreate ? (
          <Switch label="创建后立即启动" checked={run.startAfterCreate} onChange={actions.onStartAfterCreate} />
        ) : null}
      </section>
    </div>
  );
}
