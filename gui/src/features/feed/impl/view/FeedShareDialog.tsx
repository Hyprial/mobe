/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.6, B08):
 * - Fallback modal when clipboard copy fails: shows the full `mobe://` reference in a read-only input pre-selected
 *   on open, a copy button with the `copy` icon and the dialog close button named 「关闭分享」 via `closeLabel`.
 */
import { useEffect, useId, useRef } from 'react';
import { Button, Dialog, Icon } from '../../../../components/primitives';

export interface FeedShareDialogProps {
  readonly link: string;
  readonly onCopy?: () => void;
  readonly onClose?: () => void;
}

const NOOP = () => {};

/** Modal displaying a full feed share reference for manual or button-triggered copying. */
export function FeedShareDialog({ link, onCopy, onClose }: FeedShareDialogProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const inputId = useId();

  useEffect(() => {
    const input = inputRef.current;
    if (!input) return;
    input.focus();
    input.select();
  }, [link]);

  return (
    <Dialog
      open
      title="分享动态 · 完整链接"
      closeLabel="关闭分享"
      closeOnBackdrop
      initialFocusRef={inputRef}
      onClose={onClose ?? NOOP}
      className="feed-share-dialog"
    >
      <div className="feed-share">
        <div className="feed-share__field">
          <label className="feed-share__label" htmlFor={inputId}>
            分享链接
          </label>
          <input
            ref={inputRef}
            id={inputId}
            type="text"
            readOnly
            className="feed-share__input ui-native-control"
            value={link}
            onFocus={(event) => event.currentTarget.select()}
          />
        </div>
        {onCopy ? (
          <div className="feed-share__actions">
            <Button
              variant="primary"
              size="sm"
              leadingIcon={<Icon name="copy" size="sm" />}
              onClick={onCopy}
            >
              复制链接
            </Button>
          </div>
        ) : null}
      </div>
    </Dialog>
  );
}
