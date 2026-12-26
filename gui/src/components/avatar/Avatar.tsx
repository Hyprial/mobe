/**
 * Decision record (GUI rework F, 2026-12-08; D4, D11, D12):
 * - One avatar for people, Agents and group chats. Order: uploaded image, then mobé, then the first letter.
 * - People and Agents are a single mobé without a background; an Agent adds a badge at the lower right.
 *   A group chat is a rounded square tile holding the first 2–3 members' small mobés.
 * - Uploaded images are cropped round for people and Agents and to a rounded square for groups.
 * - The activity is written into the accessible name; `decorative` hides the avatar when a visible name sits beside it.
 */
import type { CSSProperties } from 'react';
import { avatarLabel, type AvatarActivity, type AvatarSubject } from './looks';
import { FIGURE_VIEWBOX, MobeFigure, MobeGroup } from './MobeFigure';
import './avatar.css';
import { genMode, generatedAvatarURL, generatedGroupURL, type GenMode } from './generated';

export interface AvatarProps {
  readonly subject: AvatarSubject;
  readonly size?: number;
  readonly activity?: AvatarActivity;
  readonly decorative?: boolean;
  readonly className?: string;
}

function initial(name: string): string {
  const first = Array.from(name.trim())[0] ?? '?';
  return first.toUpperCase();
}

function AgentBadge({ size }: { readonly size: number }) {
  return (
    <span className="ui-avatar__badge" data-avatar-badge="" style={{ width: size, height: size }}>
      <svg viewBox="0 0 16 16" focusable="false" aria-hidden="true">
        <path d="M8 2.5 C8.6 6 10 7.4 13.5 8 C10 8.6 8.6 10 8 13.5 C7.4 10 6 8.6 2.5 8 C6 7.4 7.4 6 8 2.5 Z" />
      </svg>
    </span>
  );
}

const isMobe = (subject: AvatarSubject) => subject.kind === 'agent' && subject.name === 'mobe';
function generated(subject: AvatarSubject, mode: GenMode) {
  if (subject.kind === 'org' || isMobe(subject)) return null;
  if (subject.kind === 'group') {
    const seeds = subject.members.length > 0 ? subject.members.slice(0, 3).map((m, i) => m.seed ?? `${subject.name}#${i}`) : [`group:${subject.name}`];
    return <img className="ui-avatar__generated ui-avatar__generated--group" data-avatar-generated="" src={generatedGroupURL(seeds, mode)} alt="" draggable={false} />;
  }
  const seed = subject.look?.seed ?? `${subject.kind}:${subject.name}`;
  return <img className="ui-avatar__generated" data-avatar-generated="" src={generatedAvatarURL(seed, mode)} alt="" draggable={false} />;
}

function body(subject: AvatarSubject, activity: AvatarActivity) {
  if (subject.image) {
    return <img className="ui-avatar__image" src={subject.image} alt="" draggable={false} />;
  }
  const mode = genMode();
  const gen = mode ? generated(subject, mode) : null;
  if (gen) return gen;
  if (subject.kind === 'org') {
    return <span className="ui-avatar__initial">{initial(subject.name)}</span>;
  }
  if (subject.kind === 'group') {
    return subject.members.length > 0
      ? <MobeGroup members={subject.members} activity={activity} />
      : <span className="ui-avatar__initial">{initial(subject.name)}</span>;
  }
  if (subject.look) {
    return (
      <svg viewBox={FIGURE_VIEWBOX} focusable="false" aria-hidden="true">
        <MobeFigure look={subject.look} activity={activity} />
      </svg>
    );
  }
  return <span className="ui-avatar__initial">{initial(subject.name)}</span>;
}

export function Avatar({ subject, size = 36, activity = 'idle', decorative = false, className }: AvatarProps) {
  const look = subject.kind === 'group' || subject.kind === 'org' ? null : subject.look ?? null;
  const gen = genMode() !== null && subject.kind !== 'org' && !isMobe(subject);
  const fallback = !gen && !subject.image && (subject.kind === 'group' ? subject.members.length === 0 : look === null);
  const style: CSSProperties = { width: size, height: size, fontSize: Math.max(10, Math.round(size * 0.42)) };
  const a11y = decorative
    ? { 'aria-hidden': true as const }
    : { role: 'img', 'aria-label': avatarLabel(subject, activity) };
  const classes = ['ui-avatar', `ui-avatar--${subject.kind}`, fallback ? 'ui-avatar--initial' : '', className ?? '']
    .filter(Boolean)
    .join(' ');
  return (
    <span
      className={classes}
      style={style}
      data-kind={subject.kind}
      data-activity={activity}
      data-shape={look?.shape}
      data-hue={look?.hue}
      {...a11y}
    >
      {body(subject, activity)}
      {subject.kind === 'agent' ? <AgentBadge size={Math.max(12, Math.round(size * 0.4))} /> : null}
    </span>
  );
}
