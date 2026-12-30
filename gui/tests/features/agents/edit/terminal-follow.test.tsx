/**
 * The edit page's terminal facts follow the Agent directory: another run state reads the cell again, also when no
 * member is open, and the first state only marks where the page started. Hook evidence with a counted fake read.
 */
import { renderHook, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import type { AgentCellGetResult } from '../../../../src/client/generated/types';
import { useTerminalReread } from '../../../../src/features/agents/impl/launch/online-entry';

type Snapshot = AgentCellGetResult['snapshot'];

it('reads the terminal facts again after the directory reports another state', async () => {
  const fresh = { members: [{ name: 'lead', terminal: { status: 'idle' } }] } as unknown as Snapshot;
  const readCell = vi.fn(async () => ({ snapshot: fresh }) as AgentCellGetResult);
  let held = { snapshot: { members: [{ name: 'lead', terminal: { status: 'blocked' } }] } as unknown as Snapshot };
  const patch = (change: (state: typeof held) => typeof held) => { held = change(held); };
  const loadSeq = { current: 1 };
  const view = renderHook(({ run }: { run?: string }) => useTerminalReread(null, 'a.worker', readCell, loadSeq, patch, run),
    { initialProps: {} as { run?: string } });
  view.rerender({ run: 'trust' });
  expect(readCell).not.toHaveBeenCalled();
  view.rerender({ run: 'idle' });
  await waitFor(() => expect(held.snapshot).toBe(fresh));
  expect(readCell).toHaveBeenCalledTimes(1);
  view.rerender({ run: 'idle' });
  expect(readCell).toHaveBeenCalledTimes(1);
});
