/**
 * Rows of `phone-parity.md` on the device and settings pages, on a phone whose computer serves the full method table
 * (#2429, 2026-12-24).
 */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { mountPhone, press } from './support';

describe('phone device and settings pages with the full method table', () => {
  it('row 16: lists the Agents of the computer and no phone pairing', async () => {
    const phone = await mountPhone({ route: { page: 'device' } });
    const agents = await screen.findByRole('list', { name: 'Agent 列表' });
    expect(within(agents).getByRole('button', { name: /worker/ })).toBeInTheDocument();
    await phone.expectCall('agent.list');
    expect(screen.queryByRole('region', { name: '手机' })).toBeNull();
    expect(screen.queryByText('连接手机')).toBeNull();
  });

  it.each([
    ['本机模型账号', 'user.provider.tools.inspect'],
    ['平台接入', 'adapter.list'],
    ['运行诊断', 'top.snapshot'],
    ['运行诊断', 'log.page'],
    ['服务更新与迁移记录', 'autoupdate.status'],
    ['服务更新与迁移记录', 'upgrade.steps.status'],
    ['第三方依赖', 'user.provider.tools.inspect'],
  ])('row 16: 「%s」 reads %s', async (entry, method) => {
    const phone = await mountPhone({ route: { page: 'device' } });
    const button = await screen.findByRole('button', { name: entry });
    const before = phone.called(method).length;
    fireEvent.click(button);
    await waitFor(() => expect(phone.called(method).length).toBeGreaterThan(before));
  });

  it('keeps update diagnostics and migration records on the device page with read-only status', async () => {
    const phone = await mountPhone({ route: { page: 'device' } });
    await press('服务更新与迁移记录');
    const status = await screen.findByRole('region', { name: '自动更新' });
    expect(await within(status).findByText('升级调度')).toBeInTheDocument();
    expect(within(status).queryByRole('combobox', { name: '更新轨道' })).toBeNull();
    expect(within(status).queryByRole('switch', { name: '自动升级' })).toBeNull();
    expect(await screen.findByRole('region', { name: '迁移记录' })).toBeInTheDocument();
    expect(phone.called('autoupdate.configure')).toEqual([]);
    expect(phone.called('autoupdate.check')).toEqual([]);
  });

  it('keeps local update checks off the phone even with a full computer method table', async () => {
    const phone = await mountPhone({ route: { page: 'settings', section: 'updates' } });
    await phone.expectCall('autoupdate.status');
    expect(await screen.findByText('升级调度')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '检查更新' })).toBeNull();
    expect(phone.called('autoupdate.check')).toEqual([]);
  });

  it('row 18: opens the network proxy with the saved setting', async () => {
    const phone = await mountPhone({ route: { page: 'device' }, cases: { 'daemon.proxy.get': 'custom-configured' } });
    await press(/^网络代理/);
    const dialog = await screen.findByRole('dialog', { name: '网络代理' });
    await phone.expectCall('daemon.proxy.get');
    await waitFor(() => expect(within(dialog).getByLabelText(/^代理地址/)).toHaveValue('http://proxy.example.test:8080'));
  });

  it('row 18: tests and saves the network proxy', async () => {
    const phone = await mountPhone({
      route: { page: 'device' },
      cases: { 'daemon.proxy.get': 'custom-configured', 'daemon.proxy.test': 'proxy-working' },
      answers: { 'daemon.proxy.set': ({ expectedRevision, ...saved }) => ({ ...saved, revision: expectedRevision + 1, source: 'custom' }) },
    });
    await press(/^网络代理/);
    const dialog = within(await screen.findByRole('dialog', { name: '网络代理' }));
    const address = () => dialog.getByLabelText(/^代理地址/);
    await waitFor(() => expect(address()).toHaveValue('http://proxy.example.test:8080'));
    fireEvent.click(dialog.getByRole('button', { name: '测试连接' }));
    await phone.expectCall('daemon.proxy.test', { expectedRevision: 3 });
    expect(await dialog.findByRole('region', { name: '连接测试结果' })).toBeInTheDocument();
    fireEvent.change(address(), { target: { value: 'http://proxy.example.test:9090' } });
    fireEvent.click(dialog.getByRole('button', { name: '保存' }));
    await phone.expectCall('daemon.proxy.set', {
      expectedRevision: 3, mode: 'custom', endpoint: 'http://proxy.example.test:9090', noProxy: ['.example.test'],
    });
    expect(await screen.findByText('已保存代理设置。')).toBeInTheDocument();
  });

  it('row 20: shows and saves the display name', async () => {
    const phone = await mountPhone({ route: { page: 'settings' }, cases: { 'user.profile.get': 'named' } });
    await press(/^显示名称/);
    const field = await screen.findByRole('textbox', { name: '显示名称' });
    await waitFor(() => expect(field).toHaveValue('Alice Chen'));
    fireEvent.change(field, { target: { value: 'Alice C.' } });
    await press('保存');
    await phone.expectCall('user.profile.set', { displayName: 'Alice C.', expectedRevision: 2 });
  });

  it.each([
    { entry: '本机模型账号', label: /^接入 AI.*本机模型账号/ },
    { entry: '第三方依赖', label: /^第三方依赖/ },
  ])('row 21: opens 「$entry」 from the settings', async ({ entry, label }) => {
    const phone = await mountPhone({ route: { page: 'settings' } });
    const row = await waitFor(() => {
      const found = screen.getAllByRole('button', { name: label }).filter(item => item.matches('.ui-list-row'));
      expect(found).toHaveLength(1);
      return found[0];
    });
    fireEvent.click(row);
    expect(await screen.findByRole('heading', { name: entry })).toBeInTheDocument();
    await phone.expectCall('user.provider.tools.inspect');
  });
});
