import { useState } from 'react';
import type { ProviderAccountsApi } from '../provider-accounts-api';
import { DeviceTools } from './DeviceTools';
import { engines, SetupChoice, type Engine, type Method } from './SetupChoices';

export function EngineSetup({ api, initialEngine = 'codex', fixed = false }: {
  api: ProviderAccountsApi; initialEngine?: Engine; fixed?: boolean;
}) {
  const [engine, setEngine] = useState<Engine>(initialEngine);
  const [method, setMethod] = useState<Method>('api-key');
  return <div className="device-tools ai-setup">
    <div className="device-tools__group ai-setup__panel">
      {fixed ? <strong>{engines[engine]}</strong> : <SetupChoice title="Harness" value={engine} onChange={setEngine}
        options={(Object.keys(engines) as Engine[]).map(value => ({ value, label: engines[value] }))} />}
      <SetupChoice title="授权方式" value={method} onChange={setMethod}
        options={[{ value: 'api-key', label: 'API Key' }, { value: 'subscription', label: '账号登录' }]} />
    </div>
    <DeviceTools key={engine} api={api} engine={engine} method={method} compact={false} />
  </div>;
}
