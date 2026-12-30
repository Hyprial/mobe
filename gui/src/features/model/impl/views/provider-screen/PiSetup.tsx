import { useEffect, useState, type ComponentProps } from 'react';
import type { UserProviderToolsInspectResult } from '../../../../../client/generated/types';
import { Button } from '../../../../../components/primitives';
import { describeCatalogFailure } from '../../catalog-failure';
import { refusedReadParameter, type ProviderAccountsApi } from '../../provider-accounts-api';
import { GatewayConsent } from '../GatewayConsent';
import { ToolRow } from '../ToolRow';

type Ports = Pick<ProviderAccountsApi, 'tools' | 'models'>;
type Result = {
  tool?: UserProviderToolsInspectResult;
  ids?: readonly string[];
  message?: string;
  pending?: ComponentProps<typeof GatewayConsent>['pending'];
};

const uncertain = '暂时无法确认本机 Pi 的版本，请重新检查。';

function canUsePi(tool?: UserProviderToolsInspectResult) {
  return tool?.tool === 'pi' && tool.state === 'installed' && !!tool.version?.trim()
    && (tool.compatibility === 'supported' || tool.compatibility === 'unknown');
}

export function PiSetup({ ports, provider, authorize }: {
  ports: Ports;
  provider: string;
  authorize?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<Result>();
  const { tools, models } = ports;
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    const { signal } = controller;
    const show = (value?: Result) => {
      if (!signal.aborted) setResult(value);
    };
    async function read(tool: UserProviderToolsInspectResult, approved: boolean) {
      if (!models || signal.aborted) return show({ tool, message: '当前设备未开放 Pi 模型目录。' });
      show();
      try {
        const params = approved ? { harness: 'pi' } as const : { harness: 'pi', connectOnly: true } as const;
        const directory = await models(params, { signal });
        const ids = directory.models.filter(item => item.kind === 'model' && item.provider === provider)
          .map(item => item.id);
        show({ tool, ids, message: directory.partial ? '网关可读，目录不完整。' : '网关可读。' });
      } catch (error) {
        if (approved || !refusedReadParameter(error, 'user.provider.models')) {
          return show({ tool, message: '未能读取 Pi 模型目录。' + describeCatalogFailure(error) });
        }
        let decided = false;
        function decide(allow: boolean) {
          if (signal.aborted || decided) return;
          decided = true;
          if (allow) void read(tool, true);
          else setAttempt(n => n + 1);
        }
        show({ pending: {
          signal, tools, engine: tool, harness: 'pi', compatibility: true,
          allow: () => decide(true), recheck: () => decide(false),
        } });
      }
    }
    async function inspect() {
      const tool = await tools?.inspect({ tool: 'pi' }, { signal });
      if (!tool || tool.tool !== 'pi') return show({ message: uncertain });
      if (tool.state === 'missing' || (tool.state === 'installed' && tool.compatibility === 'unsupported')) {
        return show({ tool, message: '请先按指引安装兼容的 Pi，再检查连接。' });
      }
      if (!canUsePi(tool)) return show({ message: uncertain });
      await read(tool, false);
    }
    show();
    void inspect().catch(() => show({ message: uncertain }));
    return () => controller.abort();
  }, [open, tools, models, provider, attempt]);
  const retry = () => setAttempt(n => n + 1);
  const ready = canUsePi(result?.tool);
  return (
    <div className="device-tools">
      <Button variant="secondary" size="sm" aria-expanded={open} onClick={() => {
        setResult(undefined);
        setOpen(!open);
      }}>项目 · Pi</Button>
      {open && result?.pending && <GatewayConsent pending={result.pending} showTool={false} />}
      {open && !result?.pending && <>
        {result?.tool && tools && <ToolRow tool="pi" row={result.tool} port={tools} recheck={retry} checking={false} />}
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
