/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.7, layer B):
 * - The popover above the input titled 提及成员 holds a listbox named 可提及的成员. Focus stays in the input; the
 *   input points at the active option (`aria-activedescendant`), so ↑↓ move, Enter chooses and Esc closes from the
 *   keyboard while typing goes on.
 * - A pointer press on an option does not take focus from the input, so choosing keeps the caret where the text
 *   goes on.
 * - While the members load the list says so; a failed read says why and offers 重试, which reads them again.
 */
import { Avatar, defaultMobeLook } from '../../../../components/avatar';
import { Button } from '../../../../components/primitives';
import { mentionKindLabel, mentionOptionLabel, type MentionCandidate, type MentionCandidatesModel } from './mention-model';

export interface MentionPopoverProps {
  readonly id: string;
  readonly model: MentionCandidatesModel;
  readonly items: readonly MentionCandidate[];
  readonly active: number;
  readonly optionId: (index: number) => string;
  readonly onChoose: (candidate: MentionCandidate) => void;
  readonly onHover: (index: number) => void;
  readonly onRetry?: () => void;
}

export function MentionPopover({ id, model, items, active, optionId, onChoose, onHover, onRetry }: MentionPopoverProps) {
  const titleId = `${id}-title`;
  return (
    <div className="chat-mention" role="group" aria-labelledby={titleId}>
      <p className="chat-mention__title" id={titleId}>提及成员</p>
      {model.status === 'loading' && items.length === 0 && (
        <p className="chat-mention__line" role="status">正在读取成员…</p>
      )}
      {model.status === 'error' && items.length === 0 && (
        <div className="chat-mention__line" role="alert">
          <span>{model.error ?? '成员暂时读不到。'}</span>
          {onRetry && <Button variant="text" size="sm" onClick={onRetry}>重试</Button>}
        </div>
      )}
      {model.status === 'ready' && items.length === 0 && (
        <p className="chat-mention__line" role="status">没有匹配的成员</p>
      )}
      <ul className="chat-mention__list" id={id} role="listbox" aria-label="可提及的成员">
        {items.map((candidate, index) => (
          <li
            key={candidate.id}
            id={optionId(index)}
            className="chat-mention__option"
            role="option"
            aria-selected={index === active}
            aria-label={mentionOptionLabel(candidate)}
            data-active={index === active || undefined}
            onMouseDown={(event) => event.preventDefault()}
            onMouseEnter={() => onHover(index)}
            onClick={() => onChoose(candidate)}
          >
            <Avatar subject={{ kind: candidate.kind, name: candidate.name, look: defaultMobeLook(candidate.id) }}
              size={24} decorative />
            <span className="chat-mention__name">{candidate.name}</span>
            <span className="chat-mention__kind">{mentionKindLabel(candidate.kind)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
