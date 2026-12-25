/**
 * Decision record (#1283, 2026-12-22):
 * - Listing accounts or models can register or start the local service. Read its status first,
 *   and wait for explicit consent if we cannot confirm that it is already running.
 * - A decision belongs to one read. Closing the view, changing device or retrying cancels it.
 */
import { useCallback, useState } from 'react';
import type { UserProviderToolsInspectResult as Inspection } from '../../../../client/generated/types';
import { Button } from '../../../../components/primitives';
import { refusedReadParameter, type ProviderAccountsApi } from '../provider-accounts-api';
import { READ_PARAMETER_REFUSAL } from '../provider-copy';
import { ToolRow } from './ToolRow';
import type { InstallStage } from './ToolInstall';
import { engines, type Engine } from './SetupChoices';

type Tools = ProviderAccountsApi['tools'];
type Harness = Exclude<Engine, 'agy'> | 'jev';
type Choice = 'allow' | 'recheck' | 'cancel';

interface Pending {
  readonly signal: AbortSignal;
  readonly tools: Tools;
  readonly harness?: Harness;
  readonly gateway?: Inspection;
  readonly engine?: Inspection;
  readonly compatibility: boolean;
  readonly allow: () => void;
  readonly recheck: () => void;
}

async function inspect(tools: Tools, tool: Inspection['tool']) {
  try {
    const row = await tools?.inspect({ tool });
    return row?.tool === tool ? row : undefined;
  } catch {
    return undefined;
  }
}

export function useGatewayConsent(tools: Tools, harness?: Harness) {
  const [decision, setDecision] = useState<Pending>();
  const read = useCallback(async <T,>(signal: AbortSignal, request: (permission?: 'allow-start') => Promise<T>) => {
    while (!signal.aborted) {
      const gateway = await inspect(tools, 'magpie');
      if (signal.aborted) return null;
      const running = gateway?.state === 'installed' && gateway.service === 'running';
      if (running) {
        try {
          return { value: await request(), listOnly: false };
        } catch (error) {
          if (signal.aborted) return null;
          if (!refusedReadParameter(error, harness ? 'user.provider.models' : 'user.provider.list')) throw error;
        }
      }
      const engine = harness && harness !== 'jev' ? await inspect(tools, harness) : undefined;
      if (signal.aborted) return null;
      const choice = await new Promise<Choice>(resolve => {
        const prompt = {
          tools, signal, harness, gateway, engine, compatibility: running,
          allow: () => finish('allow'),
          recheck: () => finish('recheck'),
        };
        function finish(result: Choice) {
          signal.removeEventListener('abort', cancel);
          setDecision(current => current === prompt ? undefined : current);
          resolve(result);
        }
        function cancel() { finish('cancel'); }
        signal.addEventListener('abort', cancel, { once: true });
        setDecision(prompt);
      });
      if (choice === 'cancel' || signal.aborted) return null;
      if (choice === 'allow') return { value: await request('allow-start'), listOnly: running && !harness };
    }
    return null;
  }, [tools, harness]);
  const pending = decision && decision.tools === tools && decision.harness === harness && !decision.signal.aborted
    ? decision : undefined;
  return { read, pending };
}

export function GatewayConsent({ pending, showTool = true }: {
  pending: Pending;
  showTool?: boolean;
}) {
  const { tools, gateway, harness, engine, recheck, compatibility } = pending;
  const [stage, setStage] = useState<InstallStage>();
  const running = stage === 'running';
  return <div className="device-tools">
    {compatibility && <p role="alert">{READ_PARAMETER_REFUSAL}。{!harness && '本次只查看账号列表，不读取服务商目录。'}</p>}
    {!tools && <p>当前连接无法检测本机 Magpie 的运行状态。</p>}
    {tools && showTool && <div className="device-tools__group">
      <ToolRow tool="magpie" port={tools} row={gateway} checking={false} recheck={recheck} onStage={setStage} />
    </div>}
    {tools && harness && harness !== 'jev' && <p>{engines[harness]} {engine?.state === 'installed'
      ? engine.version || '已安装' : engine?.state === 'missing' ? '未安装' : '检测失败'}</p>}
    {gateway?.state === 'missing' && <p>请安装 Magpie 后重新检查。若已有运行中的网关，也可直接尝试读取。</p>}
    <p>mobe 会先连接已有网关。连接不上时，可为当前用户注册或启动 Magpie 服务。注册后，服务会随系统启动或在登录时启动，退出 mobe 后仍会运行。</p>
    <div className="device-tools__actions">
      <Button type="button" variant="primary" disabled={running} onClick={pending.allow}>
        {harness ? '允许并读取模型' : compatibility ? '允许并查看账号列表' : '允许并读取服务商'}
      </Button>
      {tools && <Button type="button" disabled={running} onClick={recheck}>{stage === 'ended' ? '重新检测' : '重新检查'}</Button>}
    </div>
  </div>;
}
