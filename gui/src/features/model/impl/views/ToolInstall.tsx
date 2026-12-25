import { useEffect, useRef, useState } from 'react';
import type { UserProviderToolsInstallResult as Receipt } from '../../../../client/generated/types';
import { Button } from '../../../../components/primitives';
import type { ProviderAccountsApi } from '../provider-accounts-api';

const phases = {
  starting: '准备下载', downloading: '正在下载', verifying: '正在校验 SHA-256', publishing: '正在安装',
  canceled: '已取消安装', failed: '安装失败', installed: '文件已安装，正在重新检查',
};
const failures: Record<string, string> = {
  download: '：连不上下载地址。请检查网络或代理设置后重试，或按指引手动安装。',
  integrity: '：下载的文件校验不对，没有安装。请重试，或按指引手动安装。',
  destination: '：不能写入 ~/.local/bin。请检查该目录的权限，以及是否已经装过 Magpie。',
  space: '：磁盘空间不够。请清理后重试。',
  slow: '：下载太慢，已停止。请稍后重试，或按指引手动安装。',
  server: '：下载地址返回了错误。请稍后重试，或按指引手动安装。',
  disk: '：写入文件时出错。请重试，或按指引手动安装。',
};
const unknownFailure = '。请重试，或按指引手动安装。';
type Port = NonNullable<ProviderAccountsApi['tools']>;

const megabytes = (bytes: number) => Math.round(bytes / (1024 * 1024));

export function ToolInstall({ port, recheck, checking, cleared, onRunning }: {
  port: Port; recheck: () => void; checking: boolean; cleared?: number; onRunning?: (running: boolean) => void;
}) {
  const [confirm, setConfirm] = useState(false);
  const [job, setJob] = useState<Receipt>();
  const [busy, setBusy] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const generation = useRef(0);
  const active = job && !['installed', 'failed', 'canceled'].includes(job.phase);
  useEffect(() => () => { generation.current++; }, []);
  const ended = job?.phase === 'failed' || job?.phase === 'canceled';
  const running = Boolean(busy || active);
  useEffect(() => { onRunning?.(running); }, [running, onRunning]);
  useEffect(() => () => onRunning?.(false), [onRunning]);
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
    <span role="status">{phases[job.phase]} · {megabytes(job.received)} / {megabytes(job.total)} MB</span>
    <progress aria-label="Magpie 下载进度" value={job.received} max={job.total || 1} />
    <Button disabled={busy} onClick={() => run(() => port.cancel!({ operationId: job.operationId }), true)}>取消安装</Button>
  </div>;
  if (busy) return <p role="status">正在请求安装…</p>;
  return <>
    {unknown && <p role="alert">安装结果未知，请以重新检查的结果为准。</p>}
    {job && <p role="status">{phases[job.phase]}{job.phase === 'failed' && (failures[job.reason] ?? unknownFailure)}</p>}
    {!checking && (confirm ? <div className="device-tools">
      <p>从 GitHub 下载 Magpie，约 100 MB，不需要管理员权限</p>
      <details>
        <summary>详细信息</summary>
        <p>来源：GitHub yetone/magpie-releases，版本 0.1.7042。精确大小：linux-amd64 112,337,058 字节，linux-arm64 103,219,362 字节，darwin-amd64 113,876,768 字节，darwin-arm64 105,395,586 字节。核对 SHA-256 后写入 ~/.local/bin/magpie。不会覆盖文件或启动服务。</p>
      </details>
      <div className="device-tools__actions">
        <Button onClick={() => setConfirm(false)}>返回</Button>
        <Button variant="primary" onClick={() => {
          setConfirm(false);
          setJob(undefined);
          run(() => port.install!({ tool: 'magpie', approve: true }));
        }}>确认下载安装</Button>
      </div>
    </div> : <Button size="sm" onClick={() => setConfirm(true)}>{job?.phase === 'failed' ? '重试安装' : '自动安装'}</Button>)}
  </>;
}
