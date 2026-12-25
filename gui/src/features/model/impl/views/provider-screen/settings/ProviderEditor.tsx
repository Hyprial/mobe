import { useState, type ReactNode } from 'react';
import type { UserProviderCatalogResult, UserProviderUpdateParams } from '../../../../../../client/generated/types';
import { Button, Dialog, type DialogAction } from '../../../../../../components/primitives';
import type { ProviderRowModel } from '../../../provider-keys-view-model';
import type { ProviderKeysActions } from '../../../use-provider-keys-controller';
import { PAGE_COPY } from '../../../provider-copy';
import { ModelPreferences, type Preference } from './ModelPreferences';
import './provider-editor.css';

type Detail = NonNullable<ProviderRowModel['detail']>;
type Settings = NonNullable<UserProviderUpdateParams['settings']>;
type Mode = Settings['mode'];
type Directory = NonNullable<UserProviderCatalogResult['directory']>;

const modes: Record<Mode, string> = {
  all: '供应商列表', selected: '仅所选', best: '每系最新', free: '仅免费', usage: '仅看用量',
};

interface Props {
  readonly open: boolean;
  readonly detail: Detail;
  readonly directory?: Directory;
  readonly enabled: ReadonlySet<string>;
  readonly busy: boolean;
  readonly onUpdate: ProviderKeysActions['onUpdate'];
  readonly onClose: () => void;
  readonly children: ReactNode;
}

function options(directory: Directory | undefined, enabled: ReadonlySet<string>) {
  const groups = directory?.groups?.map((item) => ({ id: item.id, label: item.name })) ?? [];
  const models = directory?.providers.flatMap((row) => row.ready && enabled.has(row.provider)
    ? (row.models ?? []).filter((item) => item.on && !item.noAPI).map((item) => ({
        id: row.provider + '/' + item.id, label: row.name + ' · ' + item.name,
      }))
    : []) ?? [];
  return [...groups, ...models];
}

export function ProviderEditor({ open, detail, directory, enabled, busy, onUpdate, onClose, children }: Props) {
  const [mode, setMode] = useState(detail.mode);
  const [chosen, setChosen] = useState(detail.selected ?? []);
  const [unlisted, setUnlisted] = useState(detail.unlisted ?? false);
  const [fallback, setFallback] = useState(detail.fallback ?? []);
  const [confirmation, setConfirmation] = useState<'discard' | 'remove' | null>(null);
  const [query, setQuery] = useState('');
  const [extra, setExtra] = useState('');
  const [limits, setLimits] = useState<ReadonlyMap<string, string>>(new Map());
  const [changes, setChanges] = useState<ReadonlyMap<string, Preference>>(new Map());
  const preferences = [...changes.values()];
  const editPreference = (id: string, change: Partial<Preference>) => setChanges((previous) => {
    const next = new Map(previous);
    const values = { ...previous.get(id), ...change, id };
    if (Object.entries(values).some(([key, value]) => key !== 'id' && value !== undefined)) next.set(id, values);
    else next.delete(id);
    return next;
  });
  const invalidPreference = preferences.some(({ output, name }) =>
    (output !== undefined && (!Number.isInteger(output) || output < 1 || output > 2147483647))
    || (name !== undefined && (name.trim() !== name || name.includes('://'))));
  const windows = [...limits].map(([id, value]) => ({ id, tokens: Number(value) }));
  const invalidWindow = windows.some(({ tokens }) => !Number.isInteger(tokens) || tokens < 1 || tokens > 2147483647);
  const revision = detail.revision;
  const removable = Boolean(onUpdate && revision);
  const editable = Boolean(removable && detail.canEditModels && detail.models && detail.selected && detail.fallback && mode);
  const incomplete = removable && !(detail.models && detail.fallback && mode && detail.unlisted !== undefined);
  const dirty = editable && (detail.mode !== mode || unlisted !== detail.unlisted || limits.size > 0 || preferences.length > 0
    || JSON.stringify(fallback) !== JSON.stringify(detail.fallback) || Boolean(extra.trim())
    || (mode === 'selected' && JSON.stringify(chosen) !== JSON.stringify(detail.selected)));
  const added = extra.trim();
  const invalidId = added.length > 512 || /[\s?#@\\]|:\/\//.test(added);
  const models = mode === 'selected' ? [...new Set([...chosen, ...(added ? [added] : [])])] : mode === 'best' ? chosen : [];
  const effortSummary = (item: NonNullable<Detail['models']>[number]) => {
    const levels = changes.get(item.id)?.efforts ?? item.selectedEfforts ?? item.efforts;
    return levels?.length ? levels.join(' · ') : item.unknownEfforts ? '未指定' : '不发送推理字段';
  };
  const toggle = (id: string) => {
    const rows = mode === 'selected' ? chosen : detail.models?.filter((item) => item.on).map((item) => item.id) ?? [];
    setChosen(rows.includes(id) ? rows.filter((item) => item !== id) : [...rows, id]);
    setMode('selected');
  };
  const discard = () => {
    if (busy) return;
    if (dirty) setConfirmation('discard');
    else onClose();
  };
  const target = { provider: detail.provider, expectedRevision: revision ?? '' };
  const save = () => {
    if (!mode || busy || !editable || !dirty || invalidId || invalidWindow || invalidPreference || (mode === 'selected' && !models.length)) return;
    onUpdate?.({ ...target, action: 'save', settings: {
      mode, models, unlisted, fallback, ...(windows.length ? { windows } : {}), ...(preferences.length ? { preferences } : {}),
    } });
  };
  const buttons: DialogAction[] = [
    ...(removable ? [{ label: '移除供应商', variant: 'danger' as const, disabled: busy, onClick: () => setConfirmation('remove') }] : []),
    { label: dirty ? '取消' : '关闭', disabled: busy, onClick: discard },
    ...(editable ? [{ label: '保存', variant: 'primary' as const, onClick: save,
      disabled: busy || !dirty || invalidId || invalidWindow || invalidPreference || (mode === 'selected' && !models.length) }] : []),
  ];
  if (confirmation) {
    const remove = confirmation === 'remove';
    return (
      <Dialog open={open} title={remove ? '移除供应商' : '放弃修改'} onClose={() => setConfirmation(null)}
        actions={[
          { label: '取消', disabled: busy, onClick: () => setConfirmation(null) },
          { label: remove ? '确认移除' : '放弃', variant: 'danger', disabled: busy,
            onClick: () => remove ? onUpdate?.({ ...target, action: 'remove', confirm: true }) : onClose() },
        ]}>
        {remove ? (
          <p>确认从本机 Magpie 移除 {detail.name}（{detail.provider}）？{detail.subscription
            ? '此操作会隐藏供应商，保留登录账号。' : '此操作将一并移除该供应商的密钥。'}使用其模型的 Agent 可能无法继续运行。</p>
        ) : <p>是否放弃未保存的修改？</p>}
      </Dialog>
    );
  }
  const available = options(directory, enabled);
  const needle = query.trim().toLowerCase();
  const suggestions = available.filter(({ id, label }) =>
    !fallback.includes(id) && (!needle || (id + ' ' + label).toLowerCase().includes(needle)));
  return (
    <Dialog open={open} title={detail.name} className="provider-editor" onClose={discard} actions={buttons}>
      <fieldset className="provider-editor__field" disabled={Boolean(dirty) || busy}>{children}</fieldset>
      <fieldset className="provider-editor__field provider-models" disabled={busy || !editable}>
        <legend>模型</legend>
        <div className="provider-models__modes">
          {(Object.keys(modes) as Mode[]).map((entry) => entry !== 'free' || detail.mode === 'free' ?
            <Button key={entry} size="compact" variant="ghost" aria-pressed={mode === entry} onClick={() => {
              setMode(entry);
              if (entry !== 'selected') setExtra('');
            }}>{modes[entry]}</Button> : null)}
        </div>
        {detail.models === undefined ? <p>模型列表未知</p> : detail.models.length === 0 ? <p>暂无模型</p> : (
          <ul className="provider-models__list">
            {detail.models.map((item) => (
              <li key={item.id}>
                <label>
                  <input type="checkbox" checked={mode === 'selected' ? chosen.includes(item.id) : mode === 'usage' ? false : item.on}
                    onChange={() => toggle(item.id)} />
                  <strong>{item.id}</strong>
                </label>
                {item.name !== item.id && <span>{item.name}</span>}
                {item.noAPI && <span>此供应商没有匹配的协议端点</span>}
                <span>上下文窗口 {item.context?.toLocaleString('en-US') ?? '未知'}</span>
                {item.output && <span>最大输出 {item.output.toLocaleString('en-US')}</span>}
                {item.images && <span>支持图片输入</span>}
                {item.efforts?.length ? <span>推理档位 {effortSummary(item)}</span> : null}
              </li>
            ))}
            {mode === 'selected' && chosen.filter((id) => !detail.models?.some((m) => m.id === id)).map((id) => (
              <li key={id}><label><input type="checkbox" checked onChange={() => toggle(id)} />{id}</label></li>
            ))}
          </ul>
        )}
        {editable && (
          <div className="provider-editor__add">
            <input aria-label="添加模型 ID" className="ui-native-control" placeholder="添加模型 ID…" value={extra}
              onChange={(event) => { setExtra(event.target.value); setMode('selected'); }} />
            <Button variant="ghost" size="sm" disabled={!added || invalidId} onClick={() => {
              setChosen(models);
              setExtra('');
            }}>添加模型</Button>
          </div>
        )}
        {mode === 'selected' && !models.length && <p>请至少选择一个模型，或改为仅看用量。</p>}
        {invalidId && <p>请使用不含空格和网址的模型 ID。</p>}
        {editable && detail.models?.length ? (
          <details>
            <summary>模型设置</summary>
            {detail.models.map((item) => (
              <div className="provider-editor__preference" key={item.id}>
                <label className="provider-editor__add">{item.id} 上下文窗口
                  <input type="number" min={1} max={2147483647} className="ui-native-control"
                    placeholder={item.context?.toString() ?? '未知'} value={limits.get(item.id) ?? ''}
                    onChange={(event) => {
                      const next = new Map(limits);
                      if (event.target.value) next.set(item.id, event.target.value);
                      else next.delete(item.id);
                      setLimits(next);
                    }} />
                </label>
                <ModelPreferences item={item} draft={changes.get(item.id)} onChange={(values) => editPreference(item.id, values)} />
              </div>
            ))}
            {invalidWindow && <p>上下文窗口必须是有效的正整数。</p>}
            {invalidPreference && <p>最大输出须为有效正整数。名称不能包含网址或首尾空格。</p>}
          </details>
        ) : null}
        <label><input type="checkbox" checked={unlisted} onChange={(event) => setUnlisted(event.target.checked)} />只通过路由分组使用</label>
        {detail.listOff !== undefined && <p>拉取模型列表 · {detail.listOff ? '关闭' : '开启'}</p>}
      </fieldset>
      <details className="provider-models">
        <summary>高级</summary>
        <h3>回退顺序</h3>
        {detail.fallback === undefined ? <p>回退顺序未知</p> : !fallback.length ? <p>未配置回退模型</p> : (
          <ol className="provider-editor__order">
            {fallback.map((ref, index) => (
              <li key={ref}>
                <span>{ref}</span>
                {editable && index > 0 && <Button size="compact" variant="ghost" disabled={busy} aria-label={'上移 ' + ref}
                  onClick={() => {
                    const next = [...fallback];
                    next.splice(index - 1, 0, ...next.splice(index, 1));
                    setFallback(next);
                  }}>上移</Button>}
                {editable && <Button size="compact" variant="ghost" disabled={busy} aria-label={'移除回退 ' + ref}
                  onClick={() => setFallback(fallback.filter((entry) => entry !== ref))}>移除</Button>}
              </li>
            ))}
          </ol>
        )}
        {editable && (
          <>
            <input type="search" aria-label="查找回退模型" placeholder="添加模型或路由组…" className="ui-native-control"
              disabled={busy} value={query} onChange={(event) => setQuery(event.target.value)} />
            <div className="provider-editor__suggestions">
              {suggestions.map(({ id, label }) => (
                <Button key={id} variant="ghost" size="sm" disabled={busy} title={id} onClick={() => {
                  setFallback([...fallback, id]);
                  setQuery('');
                }}>{label} · {id}</Button>
              ))}
            </div>
          </>
        )}
      </details>
      {!editable && <p className="model-provider__scope-note">{incomplete ? PAGE_COPY.changeUnsupported : '此配置仅供查看。如需修改模型，请前往 Magpie。'}</p>}
    </Dialog>
  );
}
