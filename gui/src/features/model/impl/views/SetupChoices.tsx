import { useId } from 'react';
import { Field, Select } from '../../../../components/primitives';

export const engines = { codex: 'Codex', claude: 'Claude Code', pi: 'Pi', agy: 'Antigravity' };
export type Engine = keyof typeof engines;
export type Method = 'api-key' | 'subscription';

const keyProviders = {
  codex: ['deepseek', 'mobe'], claude: ['anthropic', 'deepseek', 'mobe'],
  pi: ['openai', 'anthropic', 'deepseek', 'kimi-coding', 'moonshot'], agy: ['google'],
};
const subscriptions = {
  codex: ['codex'], claude: ['claude'], pi: ['codex', 'claude'], agy: ['antigravity'],
};
const labels: Record<string, string> = {
  deepseek: 'DeepSeek', mobe: 'mobe', anthropic: 'Anthropic', openai: 'OpenAI', 'kimi-coding': 'Kimi Coding',
  moonshot: 'Moonshot AI', google: 'Google', codex: 'OpenAI', claude: 'Anthropic', antigravity: 'Google',
};

export function providerId(provider: string) {
  if (provider === 'claudecode') return 'claude';
  if (provider === 'agy') return 'antigravity';
  return provider;
}

export function preferences(engine: Engine, method: Method) {
  return method === 'api-key' ? keyProviders[engine] : subscriptions[engine];
}

export function SetupChoice<T extends string>({ title, value, options, onChange, disabled, compact }: {
  title: string; value: T; options: readonly { value: T; label: string }[];
  onChange: (value: T) => void; disabled?: boolean; compact?: boolean;
}) {
  const id = useId();
  if (compact) return <Field label={title} htmlFor={id}>
    <Select id={id} disabled={disabled} value={value} onValueChange={next => onChange(next as T)} options={options} />
  </Field>;
  return <div className="ai-choices" role="radiogroup" aria-label={title}>
    <strong>{title}</strong>
    <div className="device-tools__actions">
      {options.map(option => <label key={option.value}>
        <input type="radio" name={id} disabled={disabled} value={option.value} checked={option.value === value}
          onChange={() => onChange(option.value)} />
        <span>{option.label}</span>
      </label>)}
    </div>
  </div>;
}

export function ProviderIntent({ engine, method, chosen, choose, compact }: {
  engine: Engine; method: Method; chosen: string; choose: (id: string) => void; compact: boolean;
}) {
  const ids = preferences(engine, method);
  const current = providerId(chosen) || ids[0];
  const options = ids.includes(current) ? ids : [current, ...ids];
  return <>
    <SetupChoice title="模型服务商" value={current} onChange={choose} compact={compact}
      options={options.map(value => ({ value, label: labels[value] ?? value }))} />
    <p>可先选择服务商。网关就绪后会核对是否支持此授权方式。</p>
  </>;
}
