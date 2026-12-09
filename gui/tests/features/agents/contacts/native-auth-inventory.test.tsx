/*
 * Decision record (native Auth inventory, 2026-11-14; GUI rework F-d1, 2026-12-08):
 * the cases left here are the rendering contract of `NativeAuthList` with an
 * inline reader. The journey-driven cases (import bookkeeping, the shared
 * credentials API, the settings credentials section) were deleted with the
 * development journey mock and the shared credentials capability (rulings
 * Q2 = A, Q4 = D); the component itself is on the P2 must-delete list and
 * these cases go with it.
 */
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { NativeAuthList, type NativeAuthRecord } from '../../../../src/features/agents/impl/detail/native-auth';

const STORED: NativeAuthRecord = {
  actor: 'agent:owner:node:assistant', displayName: 'assistant', harness: 'claude',
  files: ['.credentials.json'], state: 'stored', missingFiles: [], errorCode: null,
  importedAt: 1000, startupConfirmedAt: null,
};

describe('native Auth inventory', () => {
  it('refreshes current-import evidence without calling an absent record a failed login', async () => {
    const user = userEvent.setup();
    const row = { actor: 'worker', displayName: 'worker', harness: 'codex', state: 'stored' as const,
      files: ['auth.json'], missingFiles: [], errorCode: null, importedAt: 1000, startupConfirmedAt: null as number | null };
    const list = vi.fn(async () => [{ ...row }]);
    render(<NativeAuthList actor="worker" api={{ list }} />);
    expect(await screen.findByText('暂无本版本成功回复记录')).toBeVisible();
    row.startupConfirmedAt = 2000;
    await user.click(screen.getByRole('button', { name: '刷新 Auth' }));
    expect(await screen.findByText('本版本成功回复')).toBeVisible();
    expect(document.querySelector('time')?.dateTime).toBe('1970-01-01T00:00:02.000Z');
    row.startupConfirmedAt = null;
    await user.click(screen.getByRole('button', { name: '刷新 Auth' }));
    expect(await screen.findByText('暂无本版本成功回复记录')).toBeVisible();
    expect(document.querySelector('time')).toBeNull();
  });
  it('shows incomplete and unreadable Auth without claiming import or startup times', async () => {
    render(<NativeAuthList actor="worker" api={{ list: async () => [
      { actor: 'worker', displayName: 'worker', harness: 'pi', files: ['auth.json'], state: 'partial', missingFiles: ['models-store.json'], errorCode: null, importedAt: null, startupConfirmedAt: null },
      { actor: 'worker', displayName: 'worker', harness: 'claude', files: [], state: 'unavailable', missingFiles: [], errorCode: 'PROVIDER_UNSAFE_PATH', importedAt: null, startupConfirmedAt: null },
    ] }} />);
    expect(await screen.findByText('文件不完整')).toBeVisible();
    expect(screen.getByText('读取失败')).toBeVisible();
    expect(screen.queryByText('已导入')).toBeNull();
    expect(screen.queryByText('暂无 Auth')).toBeNull();
    expect(screen.queryByText('导入时间')).toBeNull();
    expect(screen.queryByText('最近启动')).toBeNull();
  });

  it('discards a late read from a previous data source', async () => {
    const rows: readonly NativeAuthRecord[] = [STORED];
    let resolve!: (value: typeof rows) => void;
    const old = { list: () => new Promise<typeof rows>(r => { resolve = r; }) };
    const { rerender } = render(<NativeAuthList api={old} />);
    rerender(<NativeAuthList api={{ list: async () => [] }} />);
    await screen.findByText('暂无 Auth');
    await act(async () => resolve(rows));
    expect(screen.queryByText('assistant')).toBeNull();
  });
});
