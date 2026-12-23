import { useEffect, useId, useRef } from 'react';
import { Button, Field } from '../../../../components/primitives';
import type { ProviderAccountsApi } from '../provider-accounts-api';
import { CheckedProviderAccounts } from './CheckedProviderAccounts';
import type { ProviderKeysViewProps } from './ProviderKeysView';
import { SubscriptionLoginDialog } from './SubscriptionLoginDialog';
import { canChooseTarget } from './provider-screen/provider-capabilities';
import { ProviderIntent, SetupChoice, preferences, providerId, type Engine, type Method } from './SetupChoices';

interface SetupProps {
  engine: Engine; method: Method; ready: boolean; chosen: string; choose: (provider: string) => void; compact: boolean;
}

export function ProviderSetup({ api, ...props }: SetupProps & { api: ProviderAccountsApi }) {
  return <CheckedProviderAccounts api={api} intent={<ProviderIntent {...props} />}>
    {controller => <SetupForm {...props} {...controller} />}
  </CheckedProviderAccounts>;
}

function SetupForm({ engine, method, ready, chosen, choose, compact, model, actions }: SetupProps & ProviderKeysViewProps) {
  const id = useId();
  const field = useRef<HTMLInputElement>(null);
  const { catalog, dialog, providers, recovery } = model;
  const key = method === 'api-key';
  const preferred = preferences(engine, method);
  const choices = catalog?.choices.filter(c => c.kind === method && (key || preferred.includes(providerId(c.provider))))
    .sort((a, b) => Number(preferred.includes(b.provider)) - Number(preferred.includes(a.provider))) ?? [];
  const selected = chosen ? choices.find(c => c.provider === chosen)
    ?? choices.find(c => providerId(c.provider) === chosen) : choices[0];
  const provider = selected?.provider ?? '';
  const row = providers.find(p => p.provider === provider);
  const existing = row?.enabled && row.credentials.some(c => c.enabled && c.kind === (key ? 'key' : 'account'));
  const allowed = ready && !!selected && canChooseTarget(catalog, method, provider, new Set(providers.map(p => p.provider)),
    key ? model.canImportKey : model.canLogin);
  const locked = model.refreshing || model.outcomeUnknown || model.gateway !== 'running' || !catalog;
  const add = dialog?.kind === 'add' && dialog.provider === provider && dialog.method === method ? dialog : null;
  const busy = dialog?.kind === 'login' || (dialog?.kind === 'add' && dialog.busy);
  useEffect(() => {
    if (!locked && !busy && allowed && !existing && !add) {
      actions.onOpenAdd?.({ provider, method, ...(row ? { keepExisting: true } : {}) });
    }
  }, [locked, busy, allowed, existing, add, actions, provider, method, row]);
  if (dialog?.kind === 'login') return <SubscriptionLoginDialog model={dialog} actions={actions} />;
  if (model.refreshing || model.gateway === 'loading') return <p role="status">正在读取模型服务商…</p>;
  if (locked || !catalog) return <div role="alert">
    {model.outcomeUnknown ? '授权结果未知，请先核对。' : recovery
      ? `${recovery.title}。${recovery.hint}` : '未能读取网关目录，请核对服务和访问权限。'}
    <Button onClick={actions.onRefresh}>{!model.outcomeUnknown && recovery ? recovery.retry : '重新读取'}</Button>
  </div>;
  if (!choices.length) return <div>网关目录中没有匹配的服务商。请切换授权方式，或刷新目录。<Button onClick={actions.onRefresh}>重新读取</Button></div>;
  const label = (p: (typeof choices)[number]) => key
    ? catalog.directory?.presets.find(item => item.provider === p.provider)?.name ?? p.label
    : p.provider === 'codex' ? 'OpenAI' : ['claude', 'claudecode'].includes(p.provider) ? 'Anthropic' : 'Google';
  return <div className="device-tools">
    <SetupChoice title="模型服务商" compact={compact} value={provider} disabled={busy} onChange={choose}
      options={[...(!selected && compact ? [{ value: '', label: '请重新选择' }] : []),
        ...choices.map(p => ({ value: p.provider, label: compact ? `${label(p)} · ${p.provider}` : label(p) }))]} />
    {!selected ? <p role="alert" data-inline-feedback="blocking">原先选择的服务商不在当前列表中，请重新选择。</p>
      : !ready ? <p>复检通过后继续授权。</p>
      : existing ? <p role="status" data-inline-feedback="state">{label(selected)} · {key ? '密钥' : '账号'}已启用，可在 Agent 中选择模型。</p>
      : !allowed ? <p>此服务商限制了凭据添加。请在“模型服务商”中检查授权设置。</p>
      : add && <>
        {key ? <>
          <Field label="API Key" htmlFor={id + '-key'}>
            <input key={provider} ref={field} id={id + '-key'} type="password" className="ui-input" autoComplete="new-password" spellCheck={false} disabled={busy} />
          </Field>
          <Button variant="primary" loading={busy} onClick={() => actions.onSubmitKey?.(() => {
            const value = field.current?.value ?? '';
            if (field.current) field.current.value = '';
            return value;
          })}>保存 API Key</Button>
        </> : <Button variant="primary" onClick={actions.onBeginLogin}>使用 {label(selected)} 账号登录</Button>}
        {add.error && <p role="alert">{add.error}</p>}
      </>}
    <p>授权保存到本机 Magpie，供 Agent 共用。请在 Agent 中选择模型并发布，完成引擎绑定。</p>
  </div>;
}
