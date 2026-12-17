import { useEffect, useState } from 'react';
import type { UserProviderToolsInspectResult as Inspection } from '../../../../client/generated/types';
import { Button } from '../../../../components/primitives';
import type { ProviderAccountsApi } from '../provider-accounts-api';
import { ToolInstall } from './ToolInstall';
import { ProviderSetup } from './ProviderSetup';
import './device-tools.css';

type Tool = Inspection['tool'];
type Engine = Exclude<Tool, 'magpie'>;
type Tools = NonNullable<ProviderAccountsApi['tools']>;
const names = { magpie: 'Magpie', codex: 'Codex', claude: 'Claude Code', pi: 'Pi', agy: 'Antigravity' };
const tools: Tool[] = ['magpie', 'codex', 'claude', 'pi', 'agy'];
const services = {
  running: '服务运行中', stopped: '服务未启动', unregistered: '服务未注册',
  unknown: '服务状态未知', 'on-demand': '按需运行',
};

function Guide({ tool }: { tool: Tool }) {
  const url = document.head.querySelector<HTMLLinkElement>(`link[rel="help"]#tool-${tool}`)?.href;
  return url && new URL(url).protocol === 'https:'
    ? <a href={url} target="_blank" rel="noopener noreferrer">{names[tool]} 官方安装指引 ↗</a>
    : null;
}

function ToolRow({ tool, row, port, recheck, checking }: {
  tool: Tool; row: Inspection | undefined; port: Tools; recheck: () => void; checking: boolean;
}) {
  const [guide, setGuide] = useState(false);
  const text = !row || row.state === 'failed' ? '检测失败' : row.state === 'missing' ? '未安装'
    : `已安装 · ${row.version} · ${row.compatibility === 'unsupported' ? '版本不兼容' : row.compatibility === 'supported' ? '版本兼容' : '兼容性未验证'} · ${services[row.service]}`;
  return <div className="device-tools__row">
    <div><strong>{names[tool]}</strong><p>{text}</p></div>
    <div className="device-tools__actions">
      {row?.state === 'missing' && row.automatic && tool === 'magpie' &&
        <ToolInstall port={port} recheck={recheck} checking={checking} />}
      <Button variant="text" size="compact" onClick={() => setGuide(!guide)}>{guide ? '收起指引' : '查看安装指引'}</Button>
    </div>
    {guide && <div>
      <Guide tool={tool} />
      <p>按当前系统安装命令行工具，将 {tool} 加入 daemon 的 PATH，返回此页复检。环境变量更改后可能需要重启 daemon。</p>
      {tool === 'pi' && <p>当前 SDK 支持 0.85.1、1.2.0 和 1.3.0。</p>}
    </div>}
  </div>;
}

export function DeviceTools({ api, engine, method = 'api-key' }: {
  api: ProviderAccountsApi; engine?: Engine; method?: 'api-key' | 'subscription';
}) {
  const port = api.tools;
  const [rows, setRows] = useState<Partial<Record<Tool, Inspection>>>({});
  const [checking, setChecking] = useState(true);
  const [revision, setRevision] = useState(0);
  const [approved, setApproved] = useState(false);
  const [gateway, setGateway] = useState(false);
  const native = engine === 'agy' && !gateway;
  const required: Tool[] = native ? ['agy'] : engine ? ['magpie', engine] : tools;
  const recheck = () => { setChecking(true); setApproved(false); setRevision(n => n + 1); };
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
      setRows(next);
      setChecking(false);
    }
    void read();
    return () => { stale = true; };
  }, [engine, port, revision, native]);
  if (!port) return null;
  const ready = (tool: Tool) => rows[tool]?.state === 'installed' && rows[tool]?.compatibility !== 'unsupported';
  const blocked = required.filter(t => !ready(t));
  const render = (tool: Tool) =>
    <ToolRow key={tool} tool={tool} row={rows[tool]} port={port} recheck={recheck} checking={checking} />;
  const service = rows.magpie?.service;
  const needsStart = service !== 'running' && !approved;
  return <div className="device-tools">
    {checking && <p role="status">正在检测本机工具…</p>}
    {revision > 0 || !checking ? <>
      <p>{rows.magpie?.platform ?? rows.agy?.platform} · 安装程序不会授权账号。</p>
      {engine ? <>
        {engine === 'agy' && <>
          <p>Antigravity 本机运行使用原生 Google 登录或 Agent 自有的 GEMINI_API_KEY，无需 Magpie。网关授权不改变本机登录。<Guide tool="agy" /></p>
          <Button onClick={() => { setGateway(!gateway); setApproved(false); }}>
            {native ? '另行授权 Magpie' : '返回原生接入'}
          </Button>
        </>}
        {blocked.length ? <>
          <strong>{blocked.some(t => rows[t]?.state === 'missing') ? '还需安装' : '请核对检测结果'}</strong>
          {blocked.map(render)}
        </> : native ? render('agy') : <>
          <p>{names[engine]} {rows[engine]?.version} · Magpie {rows.magpie?.version} · {services[service ?? 'unknown']}</p>
          {required.some(t => rows[t]?.compatibility === 'unknown') && <p>版本兼容性未验证，请在使用前核对。</p>}
        </>}
        {!native && ready('magpie') && (needsStart ? <div className="device-tools">
            <p>继续访问模型服务商时，daemon 会按需注册或启动当前用户的 Magpie 服务。</p>
            <Button onClick={() => setApproved(true)}>允许并读取服务商</Button>
          </div> : <ProviderSetup key={engine + method} api={api} engine={engine} method={method} ready={!checking && !blocked.length} />)}
      </> : <>
        <strong>模型网关</strong>
        {render('magpie')}
        <strong>AI 引擎</strong>
        {tools.slice(1).map(render)}
      </>}
      {(!engine || blocked.length > 0) && <Button disabled={checking} onClick={recheck}>我已安装，重新检测</Button>}
    </> : null}
  </div>;
}
