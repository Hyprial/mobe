import { useEffect, useState } from 'react';
import type { UserProviderToolsInspectResult as Inspection } from '../../../../client/generated/types';
import { Button } from '../../../../components/primitives';
import type { ProviderAccountsApi } from '../provider-accounts-api';
import { Guide, ToolRow, services } from './ToolRow';
import { ProviderSetup } from './ProviderSetup';
import { ProviderIntent, engines } from './SetupChoices';

type Tool = Inspection['tool'];
type Engine = Exclude<Tool, 'magpie'>;
const tools: Tool[] = ['magpie', 'codex', 'claude', 'pi', 'agy'];

export function DeviceTools({ api, engine, method = 'api-key', compact = true, onCount, magpieOnly = false }: {
  magpieOnly?: boolean;
  compact?: boolean; onCount?: (installed: number | null) => void;
  api: ProviderAccountsApi; engine?: Engine; method?: 'api-key' | 'subscription';
}) {
  const port = api.tools;
  const [rows, setRows] = useState<Partial<Record<Tool, Inspection>>>({});
  const [checking, setChecking] = useState(true);
  const [revision, setRevision] = useState(0);
  const [cleared, setCleared] = useState(0);
  const [gateway, setGateway] = useState(false);
  const [intent, setIntent] = useState({ method, provider: '' });
  const chosen = intent.method === method ? intent.provider : '';
  const choose = (provider: string) => setIntent({ method, provider });
  const native = engine === 'agy' && !gateway;
  const required: Tool[] = native ? ['agy'] : engine ? ['magpie', engine] : magpieOnly ? ['magpie'] : tools;
  const recheck = () => { setChecking(true); setRevision(n => n + 1); };
  useEffect(() => {
    if (!port) return;
    let stale = false;
    setChecking(true);
    const next: Partial<Record<Tool, Inspection>> = {};
    async function read() {
      for (const tool of required) {
        try {
          const result = await port!.inspect({ tool });
          if (result.tool === tool) next[tool] = result;
        } catch {
          delete next[tool];
        }
        if (stale) return;
      }
      if (!engine && !magpieOnly && onCount) {
        const known = tools.every(t => next[t]?.state === 'installed' || next[t]?.state === 'missing');
        onCount(known ? tools.filter(t => next[t]?.state === 'installed').length : null);
      }
      setRows(next);
      setChecking(false);
    }
    void read();
    return () => { stale = true; };
  }, [engine, port, revision, native, onCount, magpieOnly]);
  if (!port) return null;
  const ready = (tool: Tool) => rows[tool]?.state === 'installed'
    && (tool === 'magpie' || rows[tool]?.compatibility !== 'unsupported');
  const blocked = required.filter(t => !ready(t));
  const render = (tool: Tool) =>
    <ToolRow key={tool} tool={tool} row={rows[tool]} port={port} recheck={recheck} checking={checking} cleared={cleared} />;
  const service = rows.magpie?.service;
  const nextStep = (service === 'unregistered' || service === 'stopped') && ready('magpie')
    && <p>下一步：到「本机模型账号」读取服务商，mobe 征得同意后启动 Magpie 服务。</p>;
  return <div className="device-tools">
    {checking && <p role="status">正在检测本机工具…</p>}
    {revision > 0 || !checking ? <>
      {engine ? <>
        {engine === 'agy' && <>
          <p>Antigravity 本机运行使用原生 Google 登录或 Agent 自有的 GEMINI_API_KEY，无需 Magpie。网关授权不改变本机登录。<Guide tool="agy" /></p>
          <Button onClick={() => setGateway(!gateway)}>
            {native ? '另行授权 Magpie' : '返回原生接入'}
          </Button>
        </>}
        {!native && !ready('magpie') && <ProviderIntent engine={engine} method={method}
          chosen={chosen} choose={choose} compact={compact} />}
        {!native && ready('magpie') && !checking &&
          <ProviderSetup key={engine + method} api={api} engine={engine} method={method} ready={!blocked.length}
            chosen={chosen} choose={choose} compact={compact} />}
        {blocked.length ? <>
          {blocked.some(t => rows[t]?.state === 'missing') && <>
            <strong>还需安装</strong>
            <div className="device-tools__group">{blocked.filter(t => rows[t]?.state === 'missing').map(render)}</div>
          </>}
          {blocked.some(t => rows[t]?.state !== 'missing') && <>
            <strong>请核对检测结果</strong>
            <div className="device-tools__group">{blocked.filter(t => rows[t]?.state !== 'missing').map(render)}</div>
          </>}
        </> : native ? render('agy') : <>
          <p>{engines[engine]} {rows[engine]?.version} · Magpie {rows.magpie?.version} · {services[service ?? 'unknown']}</p>
          {rows[engine]?.compatibility === 'unknown' && <p>版本兼容性未验证，请在使用前核对。</p>}
        </>}
      </> : magpieOnly ? render('magpie') : <>
        <h2 className="user-settings__heading">模型网关</h2>
        <div className="device-tools__group">{render('magpie')}</div>
        {nextStep}
        <h2 className="user-settings__heading">Harness</h2>
        <div className="device-tools__group">{tools.slice(1).map(render)}</div>
        <p>按需安装即可。登录、加入组织和参与群聊无需安装这些工具。安装程序不会授权账号。</p>
      </>}
      {(!engine || blocked.length > 0) && <Button disabled={checking} onClick={() => { setCleared(n => n + 1); recheck(); }}>我已安装，重新检查</Button>}
    </> : null}
  </div>;
}
