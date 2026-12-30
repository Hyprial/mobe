import { useId, useRef, useState } from 'react';
import type { UserProviderUpdateParams } from '../../../../../../client/generated/types';
import { Dialog, Field, Select } from '../../../../../../components/primitives';

type Custom = NonNullable<UserProviderUpdateParams['custom']>;
const protocols: ReadonlyArray<{ value: Custom['protocol']; label: string }> = [
  { value: 'chat', label: 'OpenAI 兼容' },
  { value: 'responses', label: 'OpenAI Responses' },
  { value: 'anthropic', label: 'Anthropic 兼容' },
  { value: 'gemini', label: 'Gemini 兼容' },
  { value: 'decide', label: 'System One' },
];

function endpointError(value: string): string {
  const host = '请在协议后补全域名或 IP 地址。';
  const format = '请填写 HTTPS 地址或本机回环服务地址。';
  if (!value) return host;
  if (!/^https?:\/\//i.test(value)) return format;
  const authority = value.slice(value.indexOf('//') + 2).split(/[/?#]/, 1)[0];
  if (!authority || authority.startsWith(':')) return host;
  if (/[?#@\\\s]/.test(value) || authority.includes('%')) return '请移除地址中的账号、空格、查询参数或片段。';
  const suffix = authority.startsWith('[') ? authority.slice(authority.indexOf(']') + 1) : authority;
  const colon = suffix.indexOf(':');
  if (colon >= 0) {
    const port = suffix.slice(colon + 1);
    if (!/^\d+$/.test(port) || Number(port) < 1 || Number(port) > 65535) return '端口必须是 1 到 65535 的整数。';
  }
  try {
    const url = new URL(value);
    if (!url.hostname) return host;
    if (url.protocol === 'https:' || url.hostname === '[::1]') return '';
    return /^127(?:\.\d{1,3}){3}$/.test(url.hostname) && authority.split(':')[0] === url.hostname ? '' : format;
  } catch {
    return host;
  }
}

export function CustomProvider({ configured, onClose, onSubmit }: {
  readonly configured: ReadonlySet<string>;
  readonly onClose: () => void;
  readonly onSubmit: (target: UserProviderUpdateParams) => void;
}) {
  const id = useId();
  const form = useRef<HTMLFormElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [addressError, setAddressError] = useState('');
  const [error, setError] = useState('');
  const [protocol, setProtocol] = useState<Custom['protocol']>('chat');
  const close = () => {
    if (input.current) input.current.value = '';
    onClose();
  };
  const save = () => {
    if (!form.current || !input.current) return;
    const data = new FormData(form.current);
    const field = (name: string) => String(data.get(name) ?? '').trim();
    const provider = field('provider');
    const label = field('label');
    const baseUrl = field('baseUrl');
    const models = [...new Set(field('models').split(/[,，\s]+/).filter(Boolean))];
    if (!label || !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(provider)) {
      setError('请填写名称，ID 使用小写字母、数字和短横线。');
      return;
    }
    if (configured.has(provider)) {
      setError('此 ID 已存在，请改用其他 ID。');
      return;
    }
    const problem = endpointError(baseUrl);
    setAddressError(problem);
    if (problem) {
      form.current.querySelector<HTMLInputElement>('[name=baseUrl]')?.focus();
      setError('');
      return;
    }
    const secret = input.current.value.trim();
    input.current.value = '';
    onSubmit({ provider, action: 'create', custom: { label, baseUrl, protocol, models }, ...(secret ? { secret } : {}) });
  };
  return (
    <Dialog open title="自定义供应商" onClose={close} closeOnBackdrop={false} className="provider-editor"
      actions={[{ label: '取消', onClick: close }, { label: '保存', onClick: save, variant: 'primary' }]}>
      <form className="model-add" ref={form} onSubmit={(event) => { event.preventDefault(); save(); }}>
        <Field label="名称" htmlFor={id + '-name'}>
          <input id={id + '-name'} name="label" className="ui-input" autoComplete="off" maxLength={512} />
        </Field>
        <Field label="ID" htmlFor={id + '-id'}>
          <input id={id + '-id'} name="provider" className="ui-input" autoComplete="off" maxLength={128} />
        </Field>
        <Field label="协议" htmlFor={id + '-api'}>
          <Select id={id + '-api'} value={protocol} options={protocols}
            onValueChange={(value) => { const option = protocols.find((p) => p.value === value); if (option) setProtocol(option.value); }} />
        </Field>
        <Field label="Base URL" error={addressError} htmlFor={id + '-base'} hint="仅限 HTTPS 或本机回环地址。请先确认这是可信的模型服务，再输入密钥。">
          <input id={id + '-base'} name="baseUrl" onChange={() => setAddressError('')} className="ui-input" autoComplete="off" spellCheck={false} maxLength={512} />
        </Field>
        <Field label="API 密钥" htmlFor={id + '-secret'} hint="本地服务可不填。">
          <input id={id + '-secret'} ref={input} className="ui-input" type="password" autoComplete="new-password" />
        </Field>
        <Field label="模型" htmlFor={id + '-models'} hint="多个模型 ID 用逗号分隔。">
          <input id={id + '-models'} name="models" className="ui-input" autoComplete="off" />
        </Field>
        {error && <p className="model-dialog__error" role="alert">{error}</p>}
      </form>
    </Dialog>
  );
}
