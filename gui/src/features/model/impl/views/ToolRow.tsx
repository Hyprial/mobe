import { useState } from 'react';
import type { UserProviderToolsInspectResult as Inspection } from '../../../../client/generated/types';
import { Button } from '../../../../components/primitives';
import type { ProviderAccountsApi } from '../provider-accounts-api';
import { ToolInstall } from './ToolInstall';
import { engines } from './SetupChoices';
import './device-tools.css';

type Tool = Inspection['tool'];
type Tools = NonNullable<ProviderAccountsApi['tools']>;
const names = { magpie: 'Magpie', ...engines };
export const services = {
  running: '服务运行中', stopped: '服务未启动', unregistered: '服务未注册',
  unknown: '服务状态未知', 'on-demand': '按需运行',
};

export function Guide({ tool }: { tool: Tool }) {
  const url = document.head.querySelector<HTMLLinkElement>(`link[rel="help"]#tool-${tool}`)?.href;
  return url && new URL(url).protocol === 'https:'
    ? <a href={url} target="_blank" rel="noopener noreferrer">{names[tool]} 官方安装指引 ↗</a>
    : null;
}

export function ToolRow({ tool, row, port, recheck, checking, cleared, onRunning }: {
  tool: Tool; row: Inspection | undefined; port: Tools; recheck: () => void; checking: boolean;
  cleared?: number; onRunning?: (running: boolean) => void;
}) {
  const [guide, setGuide] = useState(false);
  const [version, setVersion] = useState(false);
  const installed = row?.state === 'installed';
  const outdated = tool !== 'magpie' && row?.compatibility === 'unsupported';
  const judgement = tool === 'magpie' ? row?.version || '版本未报告'
    : outdated ? '版本不兼容' : row?.compatibility === 'supported' ? '版本兼容' : '兼容性未验证';
  const text = !row || row.state === 'failed' ? '检测失败' : row.state === 'missing' ? '未安装'
    : `已安装 · ${judgement} · ${services[row.service]}`;
  return <div className="device-tools__row">
    <div><strong>{names[tool]}</strong><p className={tool === 'magpie' ? 'device-tools__version' : undefined}>{text}</p></div>
    <div className="device-tools__actions">
      {row?.state === 'missing' && row.automatic && tool === 'magpie' &&
        <ToolInstall port={port} recheck={recheck} checking={checking} cleared={cleared} onRunning={onRunning} />}
      {installed && <Button size="sm" aria-label={`查看 ${names[tool]} 版本`} aria-expanded={version}
        onClick={() => setVersion(!version)}>{version ? '收起版本' : '查看版本'}</Button>}
      {(!installed || outdated) &&
        <Button size="sm" aria-expanded={guide} onClick={() => setGuide(!guide)}>{guide ? '收起指引' : '查看安装指引'}</Button>}
    </div>
    {installed && version && <p className="device-tools__detail">当前版本 · <span className="device-tools__version">{row.version || '未报告'}</span> · {row.platform}</p>}
    {guide && (!installed || outdated) && <div className="device-tools__detail">
      <Guide tool={tool} />
      <p>按官方指引安装后，回到这里点「重新检查」。如果仍显示未安装，请重启 mobe 后台再试：在设备页点「重启 daemon」。</p>
      {tool === 'pi' && <p>当前 SDK 支持 0.85.1、1.2.0、1.3.0 和 1.11.0。</p>}
    </div>}
  </div>;
}
