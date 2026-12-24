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

  it('row 18: opens the network proxy with the saved setting', async () => {
    const phone = await mountPhone({ route: { page: 'device' }, cases: { 'daemon.proxy.get': 'custom-configured' } });
    await press(/^网络代理/);
    const dialog = await screen.findByRole('dialog', { name: '网络代理' });
    await phone.expectCall('daemon.proxy.get');
    await waitFor(() => expect(within(dialog).getByLabelText('代理地址')).toHaveValue('http://proxy.example.test:8080'));
  });

  it('row 20: shows and saves the display name', async () => {
    const phone = await mountPhone({ route: { page: 'settings' }, cases: { 'user.profile.get': 'named' } });
    await press(/^显示名称/);
    const field = await screen.findByLabelText('显示名称');
    await waitFor(() => expect(field).toHaveValue('Alice Chen'));
    fireEvent.change(field, { target: { value: 'Alice C.' } });
    await press('保存');
    await phone.expectCall('user.profile.set', { displayName: 'Alice C.', expectedRevision: 2 });
  });

  it.each(['本机模型账号', '第三方依赖'])('row 21: opens 「%s」 from the settings', async (entry) => {
    const phone = await mountPhone({ route: { page: 'settings' } });
    await press(new RegExp(`^${entry}`));
    expect(await screen.findByRole('heading', { name: entry })).toBeInTheDocument();
    await phone.expectCall('user.provider.tools.inspect');
  });
});
