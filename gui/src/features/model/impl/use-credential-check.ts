import { useLayoutEffect, useRef, useState } from 'react';
import { ProviderRequestError, type ProviderAccountsApi, type ProviderCredential, type ProviderEntry } from './provider-accounts-api';
import { gatewayRecovery } from './provider-copy';

interface Check extends ProviderCredential {
  readonly provider: string;
  readonly text: string;
}

async function describeCredential(
  entries: readonly ProviderEntry[], provider: string, target: ProviderCredential,
  api: ProviderAccountsApi, signal: AbortSignal, invalidate: () => void, previous: readonly ProviderEntry[],
) {
  const providers = entries.filter(row => row.provider === provider);
  const missing = '找不到此账号，请刷新列表。';
  const ambiguous = '无法唯一识别此账号，请刷新列表。';
  const stale = (message: string) => {
    invalidate();
    return message;
  };
  if (!providers.length) return stale(missing);
  if (providers.length !== 1 || !target.id) return stale(ambiguous);
  const row = providers[0];
  const matches = target.kind === 'key'
    ? row.keys.filter(key => key.keyId === target.id)
    : row.accounts.filter(account => account.accountId === target.id);
  if (!matches.length) return stale(missing);
  if (matches.length !== 1) return stale(ambiguous);
  const old = previous.find(entry => entry.provider === provider);
  const wasEnabled = target.kind === 'key' ? old?.keys.find(key => key.keyId === target.id)?.enabled
    : old?.accounts.find(account => account.accountId === target.id)?.enabled;
  if (old?.enabled !== row.enabled || wasEnabled !== matches[0].enabled) invalidate();
  const catalog = await api.catalog?.(signal);
  const capabilities = catalog?.capabilities.filter(entry => entry.provider === provider);
  const capability = capabilities?.length === 1 ? capabilities[0] : undefined;
  if (row.enabled !== true) {
    return row.enabled === false && capability?.canSetEnabled
      ? '服务商已停用，请先启用服务商。' : stale('无法确认服务商状态，请刷新列表。');
  }
  if (target.kind === 'key' && matches[0].enabled !== true) {
    const keys = capability?.keys.filter(key => key.keyId === target.id);
    if (matches[0].enabled !== false || keys?.length !== 1 || !keys[0].canSetEnabled) {
      return stale('无法确认这把 Key 的状态，请刷新列表。');
    }
  }
  if (typeof matches[0].enabled !== 'boolean') return stale('无法确认此账号状态，请刷新列表。');
  if (!matches[0].enabled) return target.kind === 'key' ? '这把 Key 已停用。' : '此账号已停用。';
  const directory = catalog?.directory?.providers.filter(entry => entry.provider === provider);
  const entry = directory?.length === 1 ? directory[0] : undefined;
  if (entry?.models && !entry.models.some(model => model.on)) {
    return '服务商目录中没有启用的模型，请核对模型设置。';
  }
  return '本机网关可读，账号已启用。尚未核实此账号的连接和模型权限。';
}

function checkFailure(error: unknown) {
  if (error instanceof ProviderRequestError) {
    if (error.reason === 'gateway-offline') return '本机网关未运行或无法连接，请在第三方依赖中检查。';
    const recovery = gatewayRecovery(error.reason);
    if (recovery) return recovery.title;
    if (error.code === 'CALLER_NOT_AUTHORIZED') return '没有读取模型账号的权限。';
  }
  return '未能读取账号，请检查执行电脑和本机网关后重试。';
}

function identity(provider: string, target: ProviderCredential) {
  return JSON.stringify([provider, target.kind, target.id]);
}

export function useCredentialCheck(api: ProviderAccountsApi, entries: readonly ProviderEntry[], expanded: ReadonlySet<string>, blocked: boolean) {
  const [invalid, setInvalid] = useState<ReadonlySet<string>>(new Set());
  useLayoutEffect(() => { setInvalid(new Set()); }, [api, entries]);
  const active = useRef<AbortController | null>(null);
  const [result, setResult] = useState<Check | null>(null);
  useLayoutEffect(() => {
    setResult(null);
    return () => { active.current?.abort(); };
  }, [api, entries, expanded, blocked]);

  async function check(provider: string, target: ProviderCredential) {
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    const publish = (text: string) => {
      if (!controller.signal.aborted) setResult({ provider, ...target, text });
    };
    publish('正在核对账号…');
    try {
      const rows = await api.list(controller.signal);
      if (controller.signal.aborted) return;
      const invalidate = () => {
        if (!controller.signal.aborted) setInvalid(current => new Set(current).add(identity(provider, target)));
      };
      publish(await describeCredential(rows, provider, target, api, controller.signal, invalidate, entries));
    } catch (error) {
      publish(checkFailure(error));
    }
  }

  return {
    check: blocked ? undefined : check,
    stale: (provider: string, target: ProviderCredential) => invalid.has(identity(provider, target)),
    status(provider: string, target: ProviderCredential) {
      return result?.provider === provider && result.kind === target.kind && result.id === target.id
        ? result.text : undefined;
    },
  };
}
