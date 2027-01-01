import { useEffect, useRef, useState } from 'react';
import type { UserProviderImpactParams, UserProviderImpactResult } from '../../../../client/generated/types';
import { ConfirmDialog } from '../../../../components/primitives';
import type { ProviderAccountsApi } from '../provider-accounts-api';

type Props = {
  api: ProviderAccountsApi;
  target: UserProviderImpactParams;
  onConfirm: (version: string) => void;
  onCancel: () => void;
  busy?: boolean;
  displayLabel?: string;
  refreshing: boolean;
  returnOnly?: boolean;
  error?: string | null;
};

function matches(result: UserProviderImpactResult, target: UserProviderImpactParams) {
  return result.provider === target.provider && result.action === target.action && result.scope === target.scope
    && result.keyId === target.keyId && result.accountId === target.accountId
    && typeof result.complete === 'boolean' && typeof result.impactVersion === 'string'
    && /^[a-f0-9]{64}$/.test(result.impactVersion) && ['write', 'none'].includes(result.change)
    && ['yes', 'no', 'unknown'].includes(result.lastEnabled)
    && (result.refusal === undefined || ['managed-account', 'change-unsupported'].includes(result.refusal))
    && [result.affected, result.possible].every(rows => Array.isArray(rows) && rows.every(row =>
      row && typeof row.main === 'boolean' && [row.agentId, row.member, row.model].every(
        value => typeof value === 'string' && value.trim().length > 0 && value.length <= 512)));
}

function Members({ title, rows }: { title: string; rows: UserProviderImpactResult['affected'] }) {
  return <section>
    <strong>{title}</strong>
    {rows.length ? <ul>{rows.map(row =>
      <li key={JSON.stringify([row.agentId, row.member, row.model])}>
        {row.main ? '主 Agent · ' : ''}{row.agentId} · {row.member} · {row.model}
      </li>)}</ul> : <p>当前清单为空</p>}
  </section>;
}

export function ReviewImpact({
  api, target, onConfirm, onCancel, busy, error, displayLabel, refreshing, returnOnly,
}: Props) {
  const [preview, setPreview] = useState<UserProviderImpactResult | null>();
  const [attempt, setAttempt] = useState(0);
  const submitted = useRef(false);
  const { provider, action, scope, keyId, accountId } = target;
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setPreview(undefined);
    submitted.current = false;
    const request = { provider, scope, action, ...(keyId ? { keyId } : {}), ...(accountId ? { accountId } : {}) };
    async function read() {
      try {
        const result = await api.impact?.(request, { signal });
        if (!signal.aborted) setPreview(result && matches(result, request) ? result : null);
      } catch {
        if (!signal.aborted) setPreview(null);
      }
    }
    void read();
    return () => controller.abort();
  }, [api, provider, scope, action, keyId, accountId, attempt]);
  const label = action === 'disable' ? '停用' : scope === 'key' ? '删除 Key' : '退出账号';
  const item = scope === 'provider' ? '整个服务商' : displayLabel ?? (scope === 'key' ? '所选 Key' : '所选账号');
  const back = returnOnly || Boolean(error);
  const retry = preview === null;
  const allowed = !refreshing && preview && !preview.refusal && preview.change === 'write';
  return <ConfirmDialog open tone="danger" title={label + '前核对影响'} busy={busy}
    confirmLabel={back ? '返回列表' : retry ? '重新核对' : '确认' + label}
    confirmDisabled={!back && !retry && !allowed}
    onCancel={onCancel}
    onConfirm={() => {
      if (back) onCancel();
      else if (retry) setAttempt(value => value + 1);
      else if (allowed && !submitted.current) {
        submitted.current = true;
        onConfirm(preview.impactVersion);
      }
    }}
    body={<div className="model-remove">
      <p>{provider} · {item}</p>
      {refreshing && <p role="status">正在刷新账号列表，请稍后确认。</p>}
      {preview === undefined && <p role="status">正在核对本机 Agent…</p>}
      {preview === null && <p role="alert">无法核对影响。请检查网关和管理授权，或更新本机服务。</p>}
      {preview && <>
        <Members title="会失去所选模型" rows={preview.affected} />
        <Members title="可能受影响" rows={preview.possible} />
        {[...preview.affected, ...preview.possible].some(row => row.main)
          && <p>主 Agent 可能无法继续回答，需要手动更换模型。</p>}
        {!preview.complete && <p>部分选择无法核实，可能还有其他 Agent 受影响。</p>}
        {preview.lastEnabled === 'yes' && <p>这是该服务商最后一个启用的凭据。</p>}
        {preview.refusal === 'managed-account' && <p role="alert">此项受管理，不能在这里{label}。</p>}
        {preview.refusal === 'change-unsupported' && <p role="alert">当前网关不能执行此操作，请检查网关版本。</p>}
        {preview.change === 'none' && <p>该项已经停用。</p>}
        <p>仅核对本机已保存的模型选择，其他账号和直接使用网关的程序也可能受影响。</p>
      </>}
      {error && <p role="alert">{error}</p>}
    </div>} />;
}
