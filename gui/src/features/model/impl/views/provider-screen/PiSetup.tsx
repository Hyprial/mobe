import { useEffect, useState } from 'react';
import type { UserProviderToolsInspectResult } from '../../../../../client/generated/types';
import { Button } from '../../../../../components/primitives';
import type { ProviderAccountsApi } from '../../provider-accounts-api';
import { ToolRow } from '../ToolRow';

type Ports = Pick<ProviderAccountsApi, 'tools' | 'models'>;
type Result = {
  tool?: UserProviderToolsInspectResult;
  ids?: readonly string[];
  message: string;
};

async function inspect({ tools, models }: Ports, provider: string, signal: AbortSignal): Promise<Result> {
  const tool = await tools?.inspect({ tool: 'pi' }, { signal });
  if (!tool || tool.tool !== 'pi') return { message: '无法确认本机 Pi 的安装状态。' };
  if (tool.state !== 'installed' || tool.compatibility === 'unsupported') {
    return { tool, message: '请先按指引安装兼容的 Pi，再检查连接。' };
  }
  if (!models || signal.aborted) return { tool, message: '当前设备未开放 Pi 模型目录。' };
  try {
    const result = await models({ harness: 'pi', connectOnly: true }, { signal });
    const ids = result.models.filter(item => item.kind === 'model' && item.provider === provider)
      .map(item => item.id);
    return { tool, ids, message: result.partial ? '网关可读，目录不完整。' : '网关可读。' };
  } catch {
    return { tool, message: '未能读取 Pi 模型目录，请检查本机网关后重试。' };
  }
}

export function PiSetup({ ports, provider, authorize }: {
  ports: Ports;
  provider: string;
  authorize?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<Result>();
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    const { signal } = controller;
    setResult(undefined);
    inspect(ports, provider, signal).then(value => {
      if (!signal.aborted) setResult(value);
    }, () => {
      if (!signal.aborted) setResult({ message: '无法确认本机 Pi 的安装状态。' });
    });
    return () => controller.abort();
  }, [open, ports, provider, attempt]);
  const retry = () => setAttempt(n => n + 1);
  const ready = result?.tool?.state === 'installed' && result.tool.compatibility !== 'unsupported';
  return (
    <div className="device-tools">
      <Button variant="secondary" size="sm" aria-expanded={open} onClick={() => {
        setResult(undefined);
        setOpen(!open);
      }}>项目 · Pi</Button>
      {open && <>
        {result && ports.tools && <ToolRow tool="pi" row={result.tool} port={ports.tools} recheck={retry} checking={false} />}
        <p role="status">{result?.message ?? '正在检查 Pi 和本机网关…'}</p>
        {result?.ids && <>
          {result.ids.length ? <ul>{result.ids.map(id => <li key={id}>{id}</li>)}</ul>
            : <p>目录中未找到该供应商对 Pi 可见的模型。</p>}
          <p>以上是 Pi 可见的模型，未核实上游连接或单把密钥的权限。</p>
        </>}
        {ready && authorize && <>
          <p>添加的密钥保存在本机 Magpie，供本机 Agent 共用。</p>
          <Button size="sm" variant="secondary" onClick={authorize}>授权 Pi 使用此供应商</Button>
        </>}
        <Button size="sm" variant="secondary" disabled={!result} onClick={retry}>检查连接</Button>
      </>}
    </div>
  );
}
