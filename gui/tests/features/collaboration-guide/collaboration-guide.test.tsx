/**
 * Decision record (DEV-UI-07 collaboration guide, 2026-12-12):
 * - Pins #522 B06 interactions: mouse wheel down/up, dot click, left/right swipe (pointer and touch),
 *   no accidental primary button click when swiping, single-card rendering without dead pagination dots,
 *   keyboard arrows, and close/reopen persistence via history.replaceState without URL change or
 *   overwriting unrelated history state.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {
  COLLABORATION_GUIDE_HISTORY_KEY,
  type CollaborationGuideCard,
} from '../../../src/features/chat/impl/recents/guide/guide-model';
import { CollaborationGuide } from '../../../src/features/chat/impl/recents/CollaborationGuide';

const TWO_CARDS: readonly CollaborationGuideCard[] = [
  {
    id: 'join-or-create-org',
    body: '加入同一个组织，找到一起做事的人。',
    actionLabel: '加入或创建组织',
  },
  {
    id: 'create-group',
    body: '建个群，把人和助手聚在一起聊件事。',
    actionLabel: '创建群聊',
  },
];

const ONE_CARD: readonly CollaborationGuideCard[] = [
  {
    id: 'add-agent-to-group',
    body: '把助手带进群，群里的人就能直接提问。',
    actionLabel: '添加到群聊',
  },
];

afterEach(() => {
  window.history.replaceState(null, '');
});

describe('CollaborationGuide interactions (B06)', () => {
  it('paginates with wheel down/up, dots click, and pointer/touch swipe left/right without firing CTA', async () => {
    const onAction = vi.fn();
    render(<CollaborationGuide cards={TWO_CARDS} onAction={onAction} />);

    const region = screen.getByRole('region', { name: '协作引导' });
    expect(screen.getByText('加入同一个组织，找到一起做事的人。')).toBeInTheDocument();

    fireEvent.wheel(region, { deltaY: 100 });
    expect(screen.getByText('建个群，把人和助手聚在一起聊件事。')).toBeInTheDocument();

    fireEvent.wheel(region, { deltaY: -100 });
    expect(screen.getByText('加入同一个组织，找到一起做事的人。')).toBeInTheDocument();

    const dots = region.querySelectorAll<HTMLButtonElement>('.first-guide-dot');
    expect(dots).toHaveLength(2);
    expect(dots[0]).toHaveAttribute('aria-pressed', 'true');
    expect(dots[1]).toHaveAttribute('aria-pressed', 'false');

    await userEvent.click(dots[1]!);
    expect(screen.getByText('建个群，把人和助手聚在一起聊件事。')).toBeInTheDocument();
    expect(dots[1]).toHaveAttribute('aria-pressed', 'true');

    fireEvent.pointerDown(region, { pointerId: 1, clientX: 200, clientY: 20, button: 0 });
    fireEvent.pointerMove(region, { pointerId: 1, clientX: 120, clientY: 22 });
    fireEvent.pointerUp(region, { pointerId: 1, clientX: 120, clientY: 22 });
    expect(screen.getByText('加入同一个组织，找到一起做事的人。')).toBeInTheDocument();

    fireEvent.touchStart(region, { touches: [{ clientX: 60, clientY: 20 }] });
    fireEvent.touchMove(region, { touches: [{ clientX: 140, clientY: 24 }] });
    fireEvent.touchEnd(region, { changedTouches: [{ clientX: 140, clientY: 24 }] });
    expect(screen.getByText('建个群，把人和助手聚在一起聊件事。')).toBeInTheDocument();

    expect(onAction).not.toHaveBeenCalled();
  });

  it('suppresses accidental CTA click immediately after a horizontal swipe starting on the CTA button', () => {
    const onAction = vi.fn();
    render(<CollaborationGuide cards={TWO_CARDS} onAction={onAction} />);

    const cta = screen.getByRole('button', { name: '加入或创建组织' });
    fireEvent.pointerDown(cta, { pointerId: 2, clientX: 180, clientY: 16, button: 0 });
    fireEvent.pointerMove(cta, { pointerId: 2, clientX: 90, clientY: 18 });
    fireEvent.pointerUp(cta, { pointerId: 2, clientX: 90, clientY: 18 });
    fireEvent.click(cta);

    expect(screen.getByText('建个群，把人和助手聚在一起聊件事。')).toBeInTheDocument();
    expect(onAction).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));
    expect(onAction).toHaveBeenCalledTimes(1);
    expect(onAction).toHaveBeenCalledWith(TWO_CARDS[1]);
  });

  it('renders no dead dots on a single card and allows direct CTA click', async () => {
    const onAction = vi.fn();
    render(<CollaborationGuide cards={ONE_CARD} onAction={onAction} />);

    const region = screen.getByRole('region', { name: '协作引导' });
    expect(region.querySelectorAll('.first-guide-dot')).toHaveLength(0);
    expect(screen.queryByRole('group', { name: '提示分页' })).toBeNull();

    fireEvent.wheel(region, { deltaY: 100 });
    expect(screen.getByText('把助手带进群，群里的人就能直接提问。')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '添加到群聊' }));
    expect(onAction).toHaveBeenCalledTimes(1);
    expect(onAction).toHaveBeenCalledWith(ONE_CARD[0]);
  });

  it('persists close and reopen in history.state merging existing state with no URL change', async () => {
    const initialHref = window.location.href;
    window.history.replaceState({ existingKey: 'keep', nested: { step: 2 } }, '');
    const replaceSpy = vi.spyOn(window.history, 'replaceState');
    const onAction = vi.fn();
    const first = render(
      <CollaborationGuide cards={TWO_CARDS} onAction={onAction} storageScope="user:alice" />,
    );

    await userEvent.click(screen.getByRole('button', { name: '关闭引导' }));
    expect(screen.queryByRole('region', { name: '协作引导' })).toBeNull();
    expect(screen.getByRole('button', { name: '显示使用提示' })).toBeInTheDocument();
    expect(window.location.href).toBe(initialHref);
    expect(replaceSpy).toHaveBeenLastCalledWith(
      expect.objectContaining({
        existingKey: 'keep',
        nested: { step: 2 },
        [COLLABORATION_GUIDE_HISTORY_KEY]: { 'user:alice': true },
      }),
      '',
    );
    expect(window.history.state).toEqual({
      existingKey: 'keep',
      nested: { step: 2 },
      [COLLABORATION_GUIDE_HISTORY_KEY]: { 'user:alice': true },
    });
    first.unmount();

    const second = render(
      <CollaborationGuide cards={TWO_CARDS} onAction={onAction} storageScope="user:alice" />,
    );
    expect(screen.queryByRole('region', { name: '协作引导' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '显示使用提示' }));
    expect(screen.getByRole('region', { name: '协作引导' })).toBeInTheDocument();
    expect(window.location.href).toBe(initialHref);
    expect(window.history.state).toEqual({
      existingKey: 'keep',
      nested: { step: 2 },
    });
    second.unmount();

    render(<CollaborationGuide cards={TWO_CARDS} onAction={onAction} storageScope="user:alice" />);
    expect(screen.getByRole('region', { name: '协作引导' })).toBeInTheDocument();
    replaceSpy.mockRestore();
  });

  it('supports keyboard arrow navigation and keeps active card stable when card list changes', () => {
    const onAction = vi.fn();
    const { rerender } = render(<CollaborationGuide cards={TWO_CARDS} onAction={onAction} />);
    const region = screen.getByRole('region', { name: '协作引导' });

    fireEvent.keyDown(region, { key: 'ArrowRight' });
    expect(screen.getByText('建个群，把人和助手聚在一起聊件事。')).toBeInTheDocument();

    const afterOrgCreated: readonly CollaborationGuideCard[] = [
      {
        id: 'invite-members',
        body: '发个邀请链接，让对方加入你的组织。',
        actionLabel: '邀请成员',
      },
      TWO_CARDS[1]!,
    ];
    rerender(<CollaborationGuide cards={afterOrgCreated} onAction={onAction} />);
    expect(screen.getByText('建个群，把人和助手聚在一起聊件事。')).toBeInTheDocument();

    fireEvent.keyDown(region, { key: 'ArrowLeft' });
    expect(screen.getByText('发个邀请链接，让对方加入你的组织。')).toBeInTheDocument();

    rerender(<CollaborationGuide cards={[TWO_CARDS[1]!]} onAction={onAction} />);
    expect(screen.getByText('建个群，把人和助手聚在一起聊件事。')).toBeInTheDocument();
    expect(region.querySelectorAll('.first-guide-dot')).toHaveLength(0);
  });

  it('renders nothing when no cards are available even if previously dismissed', () => {
    window.history.replaceState({ [COLLABORATION_GUIDE_HISTORY_KEY]: { default: true } }, '');
    const { container } = render(<CollaborationGuide cards={[]} onAction={vi.fn()} />);
    expect(container.firstChild).toBeNull();
    expect(screen.queryByRole('button', { name: '显示使用提示' })).toBeNull();
  });
});
