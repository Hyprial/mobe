import { useLayoutEffect, useState, type ReactNode } from 'react';
import { Button, ConfirmDialog } from './primitives';

export function WithdrawPostButton({ onConfirm, busy, renderTrigger, onOverlayOpen }: {
  readonly onOverlayOpen?: () => () => void;
  readonly onConfirm: () => void;
  readonly busy: boolean;
  readonly renderTrigger?: (request: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  useLayoutEffect(() => open ? onOverlayOpen?.() : undefined, [open, onOverlayOpen]);
  const request = () => {
    if (!busy) setOpen(true);
  };
  return (
    <>
      {renderTrigger ? renderTrigger(request) : (
        <Button variant="ghost" size="sm" disabled={busy} loading={busy} onClick={event => {
          event.stopPropagation();
          request();
        }}>
          下架
        </Button>
      )}
      {open && (
        <ConfirmDialog
          open
          title="下架这条动态？"
          body="下架后，动态列表将不再显示这条内容。聊天里的原文和引用仍可见。"
          confirmLabel="确认下架"
          tone="danger"
          confirmDisabled={busy}
          onCancel={() => setOpen(false)}
          onConfirm={() => {
            setOpen(false);
            if (!busy) onConfirm();
          }}
        />
      )}
    </>
  );
}
