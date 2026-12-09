/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §1.3, §1.4, layer A):
 * - The floating input: a text area named 发消息 with the subject's placeholder, and a send button that appears
 *   once there is text. Enter sends, Shift+Enter breaks the line, and nothing is sent while an input method is
 *   composing.
 * - The draft is the controller's; the composer only reports changes. A send in flight disables sending, so one
 *   intent is one request.
 * - Attachments and voice are not drawn (P1-plan §1.4). Mentions and quotes arrive with layer B.
 */
import { useRef } from 'react';
import { IconButton } from '../../../../components/primitives';
import type { ChatComposerModel } from '../chat-view-model';

export interface ComposerProps {
  readonly model: ChatComposerModel;
  readonly onDraftChange: (draft: string) => void;
  readonly onSend?: (draft: string) => void;
}

export function Composer({ model, onDraftChange, onSend }: ComposerProps) {
  const composing = useRef(false);
  const canSend = onSend !== undefined && !model.sending && model.draft.trim().length > 0;

  function send(): void {
    if (canSend && !composing.current) onSend(model.draft);
  }

  return (
    <form className="chat-composer-float" aria-label="发送消息" onSubmit={(event) => {
      event.preventDefault();
      send();
    }}>
      <textarea
        className="chat-composer-float__input"
        aria-label="发消息"
        placeholder={model.placeholder}
        rows={1}
        value={model.draft}
        onChange={(event) => onDraftChange(event.currentTarget.value)}
        onCompositionStart={() => { composing.current = true; }}
        onCompositionEnd={() => { composing.current = false; }}
        onKeyDown={(event) => {
          if (event.key !== 'Enter' || event.shiftKey || composing.current
            || event.nativeEvent.isComposing || event.keyCode === 229) return;
          event.preventDefault();
          send();
        }}
      />
      {model.draft.trim().length > 0 && onSend && (
        <IconButton icon="paper-plane-tilt" label={model.sending ? '发送中' : '发送'} className="chat-composer-float__send"
          onClick={send} />
      )}
    </form>
  );
}
