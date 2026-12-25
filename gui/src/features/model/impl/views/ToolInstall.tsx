import { useEffect, useRef, useState } from 'react';
import type { UserProviderToolsInstallResult as Receipt } from '../../../../client/generated/types';
import { Button } from '../../../../components/primitives';
import type { ProviderAccountsApi } from '../provider-accounts-api';

const phases = {
  starting: '准备下载', downloading: '正在下载', verifying: '正在校验 SHA-256', publishing: '正在安装',
  canceled: '已取消安装', failed: '安装失败', installed: '文件已安装，正在复检',
};
const failures: Record<string, string> = {
  integrity: '，校验未通过，未执行。',
  destination: '，请检查目录权限或复检已有程序。',
  download: '，请检查网络或代理设置，也可查看安装指引手动安装。',
  slow: '，下载太慢，限时内下不完。请设置网络代理，或查看安装指引手动安装。',
  disk: '，写入磁盘失败，请检查剩余空间和目录权限。',
};
type Port = NonNullable<ProviderAccountsApi['tools']>;

export type InstallStage = 'running' | 'ended' | undefined;

export function ToolInstall({ port, recheck, checking, cleared, onStage }: {
  port: Port; recheck: () => void; checking: boolean; cleared?: number; onStage?: (stage: InstallStage) => void;
}) {
  const [confirm, setConfirm] = useState(false);
  const [job, setJob] = useState<Receipt>();
  const [busy, setBusy] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const generation = useRef(0);
  const active = job && !['installed', 'failed', 'canceled'].includes(job.phase);
  useEffect(() => () => { generation.current++; }, []);
  const ended = job?.phase === 'failed' || job?.phase === 'canceled';
  const stage: InstallStage = busy || active ? 'running' : ended ? 'ended' : undefined;
  useEffect(() => { onStage?.(stage); }, [stage, onStage]);
  useEffect(() => () => onStage?.(undefined), [onStage]);
  useEffect(() => {
    if (ended) setJob(undefined);
    setUnknown(false);
  }, [cleared]);
  function run(request: () => Promise<Receipt>, recoverCancel = false) {
    const attempt = ++generation.current;
    setBusy(true);
    setUnknown(false);
    request().then(next => {
      if (attempt !== generation.current) return;
      if (job && active && next.operationId !== job.operationId) throw new Error();
      setJob(next);
      setBusy(false);
      if (next.phase === 'installed') recheck();
    }).catch(() => {
      if (attempt !== generation.current) return;
      if (recoverCancel && job) {
        run(() => port.operation!({ operationId: job.operationId }));
        return;
      }
      setBusy(false);
      setJob(undefined);
      setUnknown(true);
      recheck();
    });
  }
  useEffect(() => {
    if (!active || !job || busy || unknown) return;
    const timer = window.setTimeout(() => run(() => port.operation!({ operationId: job.operationId })), 650);
    return () => window.clearTimeout(timer);
  }, [active, busy, job, unknown, port]);
  if (!port.install || !port.operation || !port.cancel) return null;

  if (job && active) return <div className="device-tools">
    <span role="status">{phases[job.phase]} · {job.received} / {job.total} 字节</span>
    <progress aria-label="Magpie 下载进度" value={job.received} max={job.total || 1} />
    <Button disabled={busy} onClick={() => run(() => port.cancel!({ operationId: job.operationId }), true)}>取消安装</Button>
  </div>;
  if (busy) return <p role="status">正在请求安装…</p>;
  return <>
    {unknown && <p role="alert">安装结果未知，请以重新检测的结果为准。</p>}
    {job && <p role="status">{phases[job.phase]}{failures[job.reason]}</p>}
    {!checking && (confirm ? <div className="device-tools">
      <p>从 GitHub 的 yetone/magpie-releases 下载 Magpie 0.1.7042。核对 SHA-256 后写入 ~/.local/bin/magpie，无需管理员权限。不会覆盖文件或启动服务。</p>
      <div className="device-tools__actions">
        <Button onClick={() => setConfirm(false)}>返回</Button>
        <Button variant="primary" onClick={() => {
          setConfirm(false);
          setJob(undefined);
          run(() => port.install!({ tool: 'magpie', approve: true }));
        }}>确认下载安装</Button>
      </div>
    </div> : <Button size="compact" onClick={() => setConfirm(true)}>{job?.phase === 'failed' ? '重试安装' : '自动安装'}</Button>)}
  </>;
}
