/**
 * Decision record (ppx-v1, 2026-12-12; docs/design/provider-proxy-magpie-2026-12-12.md §4):
 * - Searchable Add choice sheet presenting Subscription and API key sections over the shared Dialog
 *   primitive. Never bundles synthetic vendor rows; catalog lookup routes through useNotifyUnavailable
 *   until user.provider.catalog lands, and manual choices hand off to the existing AddProviderDialog via
 *   actions.onOpenAdd while preserving the search query (and never any secret).
 */
import { useId } from 'react';
import { Button, Dialog, Icon, ListRow } from '../../../../../components/primitives';
import { validProviderName, type AddMethod } from '../../provider-keys-view-model';

export interface ProviderAddChoiceDialogProps {
  readonly open: boolean;
  readonly query: string;
  readonly canLogin: boolean;
  readonly canImportKey: boolean;
  readonly onChangeQuery: (query: string) => void;
  readonly onChoose: (method: AddMethod, provider: string) => void;
  readonly onUnavailable: (subject: string, source: string) => void;
  readonly onClose: () => void;
}

export function ProviderAddChoiceDialog({
  open,
  query,
  canLogin,
  canImportKey,
  onChangeQuery,
  onChoose,
  onUnavailable,
  onClose,
}: ProviderAddChoiceDialogProps) {
  const searchId = useId();
  const trimmed = query.trim();
  const prefill = validProviderName(trimmed) ? trimmed : '';

  const choose = (method: AddMethod) => {
    if (method === 'subscription' && !canLogin) {
      onUnavailable('订阅账号登录', 'user.provider.login');
      return;
    }
    if (method === 'api-key' && !canImportKey) {
      onUnavailable('添加 Key', 'user.provider.login');
      return;
    }
    onChoose(method, prefill);
  };

  return (
    <Dialog
      open={open}
      title="选择模型服务商"
      onClose={onClose}
      closeOnBackdrop={false}
      className="model-choice-dialog"
      actions={[{ label: '取消', onClick: onClose, variant: 'secondary' }]}
    >
      <div className="model-choice">
        <div className="model-choice__search-row">
          <label className="ui-visually-hidden" htmlFor={searchId}>搜索服务商</label>
          <input
            id={searchId}
            type="search"
            className="ui-native-control model-choice__search"
            value={query}
            placeholder="输入服务商名称"
            autoComplete="off"
            spellCheck={false}
            onChange={(event) => onChangeQuery(event.target.value)}
          />
          <Button
            variant="secondary"
            size="sm"
            onClick={() => onUnavailable('读取预设服务商目录', 'user.provider.catalog')}
          >
            读取预设目录
          </Button>
        </div>
        <p className="model-choice__hint">
          当前未读取预设目录，可直接选择方式并手动输入服务商名。
        </p>
        <section className="model-choice__section" aria-label="订阅账号">
          <h3 className="model-choice__heading">订阅账号</h3>
          <ListRow
            title="手动输入服务商名"
            subtitle={prefill ? `使用「${prefill}」开始订阅登录` : '发起浏览器或设备码订阅登录'}
            leading={<Icon name="user" size="sm" />}
            trailing={<Icon name="arrow-right" size="sm" />}
            className="model-choice-tile"
            onClick={() => choose('subscription')}
          />
        </section>
        <section className="model-choice__section" aria-label="API Key">
          <h3 className="model-choice__heading">API Key</h3>
          <ListRow
            title="手动输入服务商名"
            subtitle={prefill ? `为「${prefill}」添加 API Key` : '输入服务商名称与 API Key'}
            leading={<Icon name="plugs-connected" size="sm" />}
            trailing={<Icon name="arrow-right" size="sm" />}
            className="model-choice-tile"
            onClick={() => choose('api-key')}
          />
        </section>
      </div>
    </Dialog>
  );
}
