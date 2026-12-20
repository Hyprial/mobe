import { useEffect, useState, type ReactNode } from 'react';
import { Button, Icon, ListRow } from '../../components/primitives';
import { ShellPage } from '../../components/shell';
import { readDeviceBindings, type AgentPorts, type DeviceBinding } from '../../features/agents';
import { DeviceTools, EngineSetup, engines, type ProviderAccountsApi } from '../../features/model';

type Inventory = Awaited<ReturnType<typeof readDeviceBindings>>;
type Engine = DeviceBinding['engine'];
type Page = 'settings' | 'ai' | 'tools' | 'add' | Engine;

function summary(result: Inventory | null | undefined) {
  if (result === undefined) return '查看已配置引擎';
  if (!result || result.partial) return '绑定待核对';
  const count = new Set(result.rows.map(row => row.engine)).size;
  return `${count} 个引擎`;
}

function BindingList({ inventory, retry, open }: {
  inventory: Inventory | null | undefined; retry: () => void; open: (engine: Engine) => void;
}) {
  if (inventory === undefined) return <p role="status" data-inline-feedback="progress">正在核对本机 Agent 的模型绑定…</p>;
  if (!inventory) return <div role="alert" data-inline-feedback="blocking">未能读取本机 Agent 的模型绑定。<Button onClick={retry}>重试</Button></div>;
  const { rows, partial } = inventory;
  const ids = [...new Set(rows.map(row => row.engine))];
  return <div className="device-tools">
    <h2 className="user-settings__heading">已接入的 AI 引擎</h2>
    {ids.length > 0 && <div className="device-tools__group">
      {ids.map(id => <ListRow key={id} title={engines[id]} onClick={() => open(id)}
        trailing={<Icon name="caret-right" />} subtitle={rows.filter(row => row.engine === id).map(row => row.model).join('、')} />)}
    </div>}
    {partial ? <div role="status" data-inline-feedback="state">部分绑定尚未确认，请核对本机 Agent 的设置。<Button onClick={retry}>重新核对</Button></div>
      : !ids.length && <p className="device-tools__group ai-setup__empty">还没有接入 AI 引擎</p>}
    <p>只列出本机 Agent 已绑定模型的引擎。添加授权后，在 Agent 中选择模型并发布。原生 Antigravity 的登录状态请在本机核对。</p>
  </div>;
}

export function DeviceSettings({ api, agents, children }: {
  api: ProviderAccountsApi; agents?: AgentPorts; children: ReactNode;
}) {
  const [page, setPage] = useState<Page>('settings');
  const [count, setCount] = useState<number | null>();
  const [inventory, setInventory] = useState<Inventory | null>();
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    if (page !== 'ai') return;
    setInventory(undefined);
    if (!agents) {
      setInventory(null);
      return;
    }
    const controller = new AbortController();
    void readDeviceBindings(agents, controller.signal).then(
      result => { if (!controller.signal.aborted) setInventory(result); },
      () => { if (!controller.signal.aborted) setInventory(null); },
    );
    return () => controller.abort();
  }, [page, agents, revision]);

  const end = (value: string) => <span className="user-settings__value device-settings__summary">{value} <Icon name="caret-right" /></span>;
  if (page === 'settings') return <ShellPage title="用户设置" className="device-settings">
    <div className="user-settings user-settings--page">
      <section className="user-settings__group" aria-label="当前设备">
        <h2 className="user-settings__heading">当前设备</h2>
        <ul className="user-settings__rows">
          <li><ListRow title="接入 AI" trailing={end(summary(inventory))} onClick={() => setPage('ai')} /></li>
          <li><ListRow title="第三方依赖" onClick={() => setPage('tools')}
            trailing={end(count === undefined ? '按需检测' : count === null ? '检测未完成' : `${count} 项已安装`)} /></li>
        </ul>
      </section>
      {children}
    </div>
  </ShellPage>;
  const list = page === 'ai';
  const tools = page === 'tools';
  const parent = list || tools ? 'settings' : 'ai';
  const title = list ? '接入 AI' : tools ? '第三方依赖' : page === 'add' ? '添加 AI 引擎' : engines[page];
  const back = () => setPage(parent);
  const initial = (Object.keys(engines) as (keyof typeof engines)[]).find(id => !inventory?.rows.some(row => row.engine === id));
  return <ShellPage className="device-settings" key={page} title={title} focusTitle onBack={back}
    backLabel={parent === 'settings' ? '返回用户设置' : '返回接入 AI'}
    actions={list && <Button variant="primary" size="sm" leadingIcon={<Icon name="plus" />} onClick={() => setPage('add')}>添加</Button>}>
    <div className="user-settings">
      {tools ? <DeviceTools api={api} onCount={setCount} />
        : list ? <BindingList inventory={inventory} retry={() => setRevision(r => r + 1)} open={setPage} />
        : page === 'add' ? <>
          <EngineSetup api={api} initialEngine={initial} />
          <div><Button onClick={back}>返回列表</Button></div>
        </> : <div className="device-tools">
          <h2 className="user-settings__heading">已绑定的模型</h2>
          {inventory?.rows.filter(row => row.engine === page).map((row, index) =>
            <div key={index} className="device-tools__group ai-setup__panel">
              <strong>{row.agent} · {row.member}</strong><p>{row.model}</p>
            </div>)}
          <p>绑定记录不提供服务商授权方式。请在设备的模型服务商中核对账号或密钥。</p>
          <Button onClick={back}>返回列表</Button>
        </div>}
    </div>
  </ShellPage>;
}
