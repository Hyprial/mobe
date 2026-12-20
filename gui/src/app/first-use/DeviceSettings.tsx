/**
 * Decision record (本机模型账号, journey M1, #1521, 2026-12-20):
 * - Settings → 本机 offers two rows: 本机模型账号 (this device's accounts and keys in Magpie, shared by every
 *   Agent here) and 第三方依赖 (installed programs). The account page is the shared `LocalModelAccounts`
 *   surface, so adding starts from a provider and no harness choice appears here; harness belongs to an Agent's
 *   「运行」 section.
 * - The landing page reads nothing: the account list is read when its page opens, the tools when theirs opens.
 * - It replaces 「接入 AI」, which listed only engines already bound by local Agents and could not show the
 *   accounts themselves.
 */
import { useState, type ReactNode } from 'react';
import { Icon, ListRow } from '../../components/primitives';
import { ShellPage } from '../../components/shell';
import { DeviceTools, LocalModelAccounts, type ProviderAccountsApi } from '../../features/model';

type Page = 'settings' | 'accounts' | 'tools';

const TITLES: Readonly<Record<Exclude<Page, 'settings'>, string>> = {
  accounts: '本机模型账号',
  tools: '第三方依赖',
};

export function DeviceSettings({ api, children }: { api: ProviderAccountsApi; children: ReactNode }) {
  const [page, setPage] = useState<Page>('settings');
  const [count, setCount] = useState<number | null>();
  const end = (value: string) => <span className="user-settings__value device-settings__summary">{value} <Icon name="caret-right" /></span>;
  if (page === 'settings') return <ShellPage title="用户设置" className="device-settings">
    <div className="user-settings user-settings--page">
      <section className="user-settings__group" aria-label="本机">
        <h2 className="user-settings__heading">本机</h2>
        <ul className="user-settings__rows">
          <li><ListRow title="本机模型账号" trailing={end('账号和 Key')} onClick={() => setPage('accounts')} /></li>
          <li><ListRow title="第三方依赖" onClick={() => setPage('tools')}
            trailing={end(count === undefined ? '按需检测' : count === null ? '检测未完成' : `${count} 项已安装`)} /></li>
        </ul>
      </section>
      {children}
    </div>
  </ShellPage>;
  return <ShellPage className="device-settings" key={page} title={TITLES[page]} focusTitle
    onBack={() => setPage('settings')} backLabel="返回用户设置">
    <div className="user-settings">
      {page === 'tools' ? <DeviceTools api={api} onCount={setCount} /> : <LocalModelAccounts api={api} />}
    </div>
  </ShellPage>;
}
