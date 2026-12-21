/**
 * Decision record (slice #1550, 2026-12-21): the daemon answers `SUBMIT_OUTCOME_UNKNOWN` when a recap edit can be
 * proved neither saved nor absent. The edit was dispatched and answered, so only the code says it is undecided:
 * the notice asks to check the latest content, history is read again and nothing is sent a second time.
 */
import { act, renderHook } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { DomainError } from '../../../src/client';
import { useRecapController } from '../../../src/features/chat/impl/controller/use-recap-controller';
import type { RecapPorts } from '../../../src/features/chat/impl/ports';

it('reports an undecided edit as unknown and reads the history again', async () => {
  const editBlock = vi.fn(async () => {
    throw new DomainError('SUBMIT_OUTCOME_UNKNOWN', 'unknown', { commitState: 'unknown' }, {
      method: 'conversations.block.edit', requestId: 'r-1', status: 500, dispatch: 'dispatched',
      catalogDigest: 'd', attempts: 1, startedAt: 1, durationMs: 1,
    });
  });
  const ports: RecapPorts = { editBlock };
  const onMutated = vi.fn();
  const { result } = renderHook(() => useRecapController({
    ports, conversationId: 'g.recapoutcomeaaaaaaaaaaaaaa', report: vi.fn(), viewBlock: vi.fn(), onMutated,
  }));
  let saved: unknown;
  await act(async () => { saved = await result.current.actions.onEditRecap?.('b.1', { message: '新正文', tags: [] }); });
  expect(saved).toBe(false);
  expect(result.current.overlays.get('b.1')?.notice).toBe('编辑结果未知，请核对最新内容。');
  expect(onMutated).toHaveBeenCalledTimes(1);
  expect(editBlock).toHaveBeenCalledTimes(1);
});
