import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import { Button, Icon } from '../../../../../components/primitives';
import type { UserProviderModelsResult } from '../../../../../client/generated/types';
import { GatewayConsent, ProviderIcon, useGatewayConsent, type ProviderAccountsApi } from '../../../../model';
import { INVALID_CATALOG, describeCatalogFailure } from './failure';
import type { AgentModelHarness, HarnessModelPorts } from '../../api/model-binding';
import './model-picker.css';

type Model = UserProviderModelsResult['models'][number];

interface Props {
  readonly harness: AgentModelHarness;
  readonly tools?: ProviderAccountsApi['tools'];
  readonly current: string;
  readonly read: HarnessModelPorts['readModelChoices'];
  readonly onPick: (model: string) => void;
  readonly onConfigure?: () => void;
}

function source(item: Model) {
  return item.kind === 'group' ? '路由组' : item.label ?? item.provider ?? item.id;
}

function sourceId(item: Model) {
  return item.kind === 'group' ? 'group/' : item.provider ?? item.id;
}

function validChoices(rows: Model[] | undefined, harness: AgentModelHarness): boolean {
  return Array.isArray(rows) && rows.every((item) =>
    item && typeof item.name === 'string' && typeof item.id === 'string' && item.id.length > 0
    && (item.kind === 'group'
      ? harness !== 'jev' && /^(group|auto)\/.+/.test(item.id)
      : item.kind === 'model' && typeof item.provider === 'string' && item.id.startsWith(item.provider + '/'))
    && (item.context === undefined || Number.isSafeInteger(item.context) && item.context > 0)
    && (item.icon === undefined || typeof item.icon === 'string')
    && (item.label === undefined || typeof item.label === 'string'))
    && new Set(rows.map(({ id }) => id)).size === rows.length;
}

export function ModelPicker({ harness, current, read, tools, onPick, onConfigure }: Props) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [models, setModels] = useState<Model[] | null>();
  const [failure, setFailure] = useState('');
  const [partial, setPartial] = useState(false);
  const { read: checkedRead, pending } = useGatewayConsent(tools, harness);
  useEffect(() => {
    if (!read || !open) return;
    setModels(undefined);
    const controller = new AbortController();
    const { signal } = controller;
    checkedRead(signal, permission => permission ? read(harness, signal, permission) : read(harness, signal)).then(outcome => {
      if (!outcome || signal.aborted) return;
      const result = outcome.value;
      const valid = validChoices(result?.models, harness);
      setFailure(valid ? '' : INVALID_CATALOG);
      setPartial(valid && result.partial === true);
      setModels(valid ? result.models : null);
    }).catch((error: unknown) => {
      if (signal.aborted) return;
      setFailure(describeCatalogFailure(error));
      setModels(null);
    });
    return () => controller.abort();
  }, [read, open, harness, attempt, checkedRead]);

  const close = () => {
    setOpen(false);
    setModels(undefined);
    setQuery('');
    setFilter('');
    trigger.current?.focus();
  };

  const handleKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      close();
      return;
    }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    const options = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('.member-model__item'));
    if (!options.length) return;
    event.preventDefault();
    const index = options.findIndex((item) => item === document.activeElement);
    const next = event.key === 'ArrowDown' ? (index + 1) % options.length : (index <= 0 ? options.length - 1 : index - 1);
    options[next]?.focus();
  };

  const sources = new Map((models ?? []).map((item) => [sourceId(item), item]));
  const needle = query.trim().toLowerCase();
  const visible = (models ?? []).filter((item) => (!filter || filter === sourceId(item))
    && [item.id, item.name, source(item)].some((value) => value.toLowerCase().includes(needle)));
  const grouped = new Map<string, Model[]>();
  for (const item of visible) {
    const key = sourceId(item);
    if (!grouped.has(key)) grouped.set(key, []);
    grouped.get(key)?.push(item);
  }
  return (
    <div className="member-model" onKeyDown={open ? handleKey : undefined}>
      <label className="agent-edit__label" htmlFor={id}>模型</label>
      <Button variant="ghost" size="sm"
        type="button" id={id} ref={trigger} className="member-model__trigger"
        aria-expanded={open} aria-controls={open ? id + '-list' : undefined}
        aria-label={current ? '切换模型 ' + current : '选择模型'} disabled={!read}
        onClick={() => open ? close() : setOpen(true)}
      >
        <span>{current || '选择模型'}</span><Icon name="caret-down" size="sm" />
      </Button>
      {!read && <p>当前连接不提供模型目录。</p>}
      {open && (
        <div id={id + '-list'} className="member-model__picker">
          {models && models.length > 0 && <input
            ref={(input) => { if (input && !input.value && document.activeElement === trigger.current) input.focus(); }}
            className="ui-native-control" type="search" aria-label="筛选可用模型" autoComplete="off"
            placeholder="筛选模型或供应商" value={query} onChange={(e) => setQuery(e.target.value)}
          />}
          {pending ? <GatewayConsent pending={pending} />
            : models === undefined ? <p role="status">正在读取模型目录</p>
              : models === null ? <p role="alert">模型目录读取失败：{failure}。</p>
                : models.length === 0 ? <p>当前引擎没有可用模型。</p> : (
                <>
                  <p role="note">目录不代表模型服务在线。更换接入或重启服务后，请刷新模型并试用。</p>
                  {partial && <p role="status">部分服务商或模型的数据格式不符，已跳过。</p>}
                  {current && !models.some((item) => item.id === current) && <p>当前选择已不在可用目录中，请重新选择。</p>}
                  <div className="member-model__body">
                    <div className="member-model__sources" role="group" aria-label="按来源筛选">
                      <Button variant="ghost" size="sm" type="button" aria-label="全部模型" aria-pressed={!filter} onClick={() => setFilter('')}>全部</Button>
                      {[...sources].map(([key, item]) => (
                        <Button variant="ghost" size="sm" key={key} type="button" title={source(item)} aria-label={source(item)}
                          aria-pressed={key === filter} onClick={() => setFilter(key)}>
                          {item.kind === 'group' ? <Icon name="users" size="sm" />
                            : <ProviderIcon icon={item.icon} initial={source(item).charAt(0).toUpperCase()} />}
                        </Button>
                      ))}
                    </div>
                    <div className="member-model__items">
                      {!visible.length && <p>没有匹配的模型</p>}
                      {[...grouped].map(([key, entries]) => (
                        <section key={key}>
                          <h4>{source(entries[0])}</h4>
                          {entries.map((item) => (
                            <Button variant="ghost" size="sm" key={item.id} type="button" className="member-model__item"
                              aria-pressed={item.id === current} onClick={() => { onPick(item.id); close(); }}>
                              <span><strong>{item.name}</strong><small>{item.id}</small></span>
                              {item.context && <span>上下文 {item.context.toLocaleString('en-US')}</span>}
                              {item.id === current && <Icon name="check" size="sm" />}
                            </Button>
                          ))}
                        </section>
                      ))}
                    </div>
                  </div>
                </>
              )}
          {models !== undefined && (
            <Button size="compact" variant="ghost" onClick={() => { setModels(undefined); setFilter(''); setAttempt(attempt + 1); }}>
              {models === null ? '重试' : '刷新模型'}
            </Button>
          )}
        </div>
      )}
      {onConfigure && <Button variant="text" size="compact" onClick={onConfigure}>去配置模型服务商</Button>}
    </div>
  );
}
