import type { UserProviderUpdateParams } from '../../../../../../client/generated/types';
import { Button } from '../../../../../../components/primitives';
import type { ProviderRowModel } from '../../../provider-keys-view-model';

type Settings = NonNullable<UserProviderUpdateParams['settings']>;
export type Preference = NonNullable<Settings['preferences']>[number];
type Model = NonNullable<NonNullable<ProviderRowModel['detail']>['models']>[number];

export function ModelPreferences({ item, draft, onChange }: {
  readonly item: Model;
  readonly draft?: Preference;
  readonly onChange: (change: Partial<Preference>) => void;
}) {
  const savedName = item.defaultName ? item.name : '';
  const selected = draft?.efforts ?? item.selectedEfforts;
  const toggle = (level: string) => {
    const next = item.efforts?.filter((name) => name === level ? !selected?.includes(name) : selected?.includes(name));
    onChange({ efforts: JSON.stringify(next) === JSON.stringify(item.selectedEfforts) ? undefined : next });
  };
  return (
    <>
      <label className="provider-editor__add">{item.id} 名称
        <input className="ui-native-control" value={draft?.name ?? savedName} maxLength={512}
          placeholder={item.defaultName ?? item.name} autoComplete="off" onChange={(event) => {
            const name = event.target.value;
            onChange({ name: name === savedName ? undefined : name });
          }} />
      </label>
      <label className="provider-editor__add">{item.id} 最大输出
        <input type="number" min={1} max={2147483647} className="ui-native-control"
          value={draft?.output ?? ''} placeholder={item.output?.toString() ?? '未知'}
          onChange={(event) => onChange({ output: event.target.value ? Number(event.target.value) : undefined })} />
      </label>
      {item.images !== undefined && (
        <div className="provider-editor__add">
          <label>
            <input type="checkbox" checked={draft?.images ?? item.images} disabled={draft?.resetImages}
              onChange={(event) => onChange({ images: event.target.checked === item.images ? undefined : event.target.checked })} />
            {item.id} 图片输入
          </label>
          {item.imageOverride && <Button size="compact" variant="ghost" type="button"
            onClick={() => onChange({ resetImages: draft?.resetImages ? undefined : true, images: undefined })}>
            {draft?.resetImages ? '取消恢复' : '恢复默认图片设置'}
          </Button>}
        </div>
      )}
      {item.efforts?.length && selected ? (
        <fieldset className="provider-editor__field provider-editor__levels">
          <legend>{item.id} 推理档位</legend>
          {item.efforts.map((level) => (
            <label key={level}>
              <input type="checkbox" checked={selected.includes(level)} aria-label={item.id + ' 推理档位 ' + level}
                onChange={() => toggle(level)} />
              {level}
            </label>
          ))}
          {item.unknownEfforts ? <p>供应商未声明推理档位，请勾选它支持的档位。</p>
            : !selected.length && <p>未选择档位，Magpie 将不发送推理字段。</p>}
        </fieldset>
      ) : null}
    </>
  );
}
