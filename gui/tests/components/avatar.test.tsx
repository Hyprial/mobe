import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { render, screen } from '@testing-library/react';
import {
  Avatar,
  MOBE_HUES,
  MOBE_SHAPES,
  avatarLabel,
  defaultMobeLook,
  type AvatarSubject,
} from '../../src/components/avatar';

const agent: AvatarSubject = { kind: 'agent', name: 'Code', look: { shape: 'bean', hue: 'purple' } };
const person: AvatarSubject = { kind: 'person', name: '小周', look: { shape: 'droplet', hue: 'pink' } };

describe('avatarLabel', () => {
  it('names the kind and the activity (D12)', () => {
    expect(avatarLabel(agent)).toBe('Code（Agent）');
    expect(avatarLabel(agent, 'working')).toBe('Code（Agent） · 进行中');
    expect(avatarLabel(agent, 'thinking')).toBe('Code（Agent） · 思考中');
    expect(avatarLabel(agent, 'stopped')).toBe('Code（Agent） · 已停止');
    expect(avatarLabel(person)).toBe('小周');
    expect(avatarLabel({ kind: 'group', name: '设计评审群', members: [] })).toBe('设计评审群（群聊）');
  });
});

describe('Avatar', () => {
  it('is an image with the accessible name by default', () => {
    render(<Avatar subject={agent} activity="working" />);
    expect(screen.getByRole('img', { name: 'Code（Agent） · 进行中' })).toBeInTheDocument();
  });

  it('is hidden from assistive technology when decorative', () => {
    const { container } = render(<Avatar subject={agent} decorative />);
    expect(screen.queryByRole('img')).toBeNull();
    expect(container.firstElementChild).toHaveAttribute('aria-hidden', 'true');
  });

  it('draws a paper mobé with the agent badge and no circle background', () => {
    const { container } = render(<Avatar subject={agent} size={40} />);
    const root = container.firstElementChild as HTMLElement;
    expect(root.dataset.kind).toBe('agent');
    expect(root.dataset.shape).toBe('bean');
    expect(root.dataset.hue).toBe('purple');
    expect(root.querySelector('svg')).not.toBeNull();
    expect(root.querySelector('[data-avatar-badge]')).not.toBeNull();
    expect(root.querySelector('circle')).toBeNull();
    expect(root.style.width).toBe('40px');
  });

  it('gives people no agent badge', () => {
    const { container } = render(<Avatar subject={person} />);
    expect(container.querySelector('[data-avatar-badge]')).toBeNull();
  });

  it('prefers an image over the mobé', () => {
    const { container } = render(<Avatar subject={{ ...person, image: 'data:image/png;base64,AA==' }} />);
    const img = container.querySelector('img');
    expect(img).not.toBeNull();
    expect(img).toHaveAttribute('src', 'data:image/png;base64,AA==');
    expect(container.querySelector('svg')).toBeNull();
  });

  it('falls back to the first letter when there is neither image nor look', () => {
    const { container } = render(<Avatar subject={{ kind: 'person', name: 'alice' }} />);
    expect(container.textContent).toBe('A');
  });

  it('puts two or three member mobés on a rounded tile for a group (D12)', () => {
    const members = [
      { shape: 'oval', hue: 'blue' },
      { shape: 'bean', hue: 'purple' },
      { shape: 'droplet', hue: 'pink' },
      { shape: 'triangle', hue: 'amber' },
    ] as const;
    const { container } = render(<Avatar subject={{ kind: 'group', name: '设计评审群', members }} />);
    const root = container.firstElementChild as HTMLElement;
    expect(root.dataset.kind).toBe('group');
    expect(root.querySelectorAll('[data-mobe-member]')).toHaveLength(3);
    const two = render(<Avatar subject={{ kind: 'group', name: '两人', members: members.slice(0, 2) }} />);
    expect(two.container.querySelectorAll('[data-mobe-member]')).toHaveLength(2);
  });

  it('marks the activity for styling and turns eyes into lines when stopped', () => {
    const { container } = render(<Avatar subject={agent} activity="stopped" />);
    const root = container.firstElementChild as HTMLElement;
    expect(root.dataset.activity).toBe('stopped');
    expect(root.querySelectorAll('[data-mobe-eye="line"]').length).toBe(2);
  });

  it('uses only --ui-* tokens for colour', () => {
    const { container } = render(<Avatar subject={agent} />);
    const html = container.innerHTML;
    expect(html).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
    expect(html).toContain('var(--ui-mobe-purple)');
    expect(html).toContain('var(--ui-mobe-purple-deep)');
  });
});

describe('mobé looks', () => {
  it('offers 4 shapes × 4 hues with the D11 names', () => {
    expect(MOBE_SHAPES.map((s) => s.label)).toEqual(['矮椭圆', '圆角三角', '弯豆', '偏斜水滴']);
    expect(MOBE_HUES.map((h) => h.label)).toEqual(['琥珀', '蓝', '紫', '粉']);
  });

  it('derives a stable look from a stable id', () => {
    expect(defaultMobeLook('agent:code')).toEqual(defaultMobeLook('agent:code'));
    const looks = new Set(Array.from({ length: 64 }, (_, i) => JSON.stringify(defaultMobeLook(`id-${i}`))));
    expect(looks.size).toBeGreaterThan(8);
  });
});

describe('avatar motion', () => {
  it('animates only when the user has not asked for reduced motion', () => {
    const css = readFileSync(join(process.cwd(), 'src/components/avatar/avatar.css'), 'utf8');
    const animated = css.indexOf('animation:');
    const guard = css.indexOf('@media (prefers-reduced-motion: no-preference)');
    expect(guard).toBeGreaterThanOrEqual(0);
    expect(animated).toBeGreaterThan(guard);
  });
});

describe('organisation avatar', () => {
  it('is an initial tile named as an organisation', () => {
    const { container } = render(<Avatar subject={{ kind: 'org', name: 'acme' }} size={28} />);
    const tile = screen.getByRole('img', { name: 'acme（组织）' });
    expect(tile).toHaveAttribute('data-kind', 'org');
    expect(tile).toHaveClass('ui-avatar--org');
    expect(tile).toHaveTextContent('A');
    expect(container.querySelector('svg')).toBeNull();
  });
});
