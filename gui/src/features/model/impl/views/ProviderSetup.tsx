import { useEffect, useId, useRef, useState } from 'react';
import { Button, Field, Select } from '../../../../components/primitives';
import type { ProviderAccountsApi } from '../provider-accounts-api';
import { useProviderKeysController } from '../use-provider-keys-controller';
import { SubscriptionLoginDialog } from './SubscriptionLoginDialog';
import { canChooseTarget } from './provider-screen/provider-capabilities';

const subscriptions = {
  codex: ['codex'], claude: ['claude', 'claudecode'], pi: ['codex', 'claude', 'claudecode'], agy: ['antigravity', 'agy'],
};

export function ProviderSetup({ api, engine, method, ready }: {
  api: ProviderAccountsApi; engine: keyof typeof subscriptions; method: 'api-key' | 'subscription'; ready: boolean;
}) {
  const { model, actions } = useProviderKeysController(api);
  const id = useId();
  const field = useRef<HTMLInputElement>(null);
  const [chosen, setChosen] = useState('');
  const { catalog, dialog, providers } = model;
  const key = method === 'api-key';
  const choices = catalog?.choices.filter(c => c.kind === method && (key || subscriptions[engine].includes(c.provider))) ?? [];
  const selected = choices.find(c => c.provider === chosen) ?? choices[0];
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
    {model.outcomeUnknown ? '授权结果未知，请先核对。' : '未能读取网关目录，请核对服务和访问权限。'}
    <Button onClick={actions.onRefresh}>重新读取</Button>
  </div>;
  if (!selected) return <div>网关目录中没有匹配的服务商。请切换授权方式，或刷新目录。<Button onClick={actions.onRefresh}>重新读取</Button></div>;
  const label = (p: (typeof choices)[number]) => key
    ? catalog.directory?.presets.find(item => item.provider === p.provider)?.name ?? p.label
    : p.provider === 'codex' ? 'OpenAI' : ['claude', 'claudecode'].includes(p.provider) ? 'Anthropic' : 'Google';
  return <div className="device-tools">
    <Field label="模型服务商" htmlFor={id}>
      <Select id={id} disabled={busy} value={provider} onValueChange={setChosen}
        options={choices.map(p => ({ value: p.provider, label: `${label(p)} · ${p.provider}` }))} />
    </Field>
    {!ready ? <p>复检通过后继续授权。</p>
      : existing ? <p role="status">已接入 {label(selected)} · 当前设备已有启用的{key ? '密钥' : '账号'}，可在 Agent 中选择模型。</p>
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
    <p>授权保存到本机 Magpie，供 Agent 共用。引擎的模型绑定和实际回复需另行核对。</p>
  </div>;
}
