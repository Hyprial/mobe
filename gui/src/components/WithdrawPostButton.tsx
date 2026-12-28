import { useState } from 'react';
import { Button, ConfirmDialog } from './primitives';

export function WithdrawPostButton({ onConfirm, busy, compact = false, className }: {
  readonly onConfirm: () => void;
  readonly busy: boolean;
  readonly compact?: boolean;
  readonly className?: string;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant="ghost" size={compact ? 'compact' : 'sm'} className={className}
        disabled={busy} loading={busy} onClick={event => {
          event.stopPropagation();
          setOpen(true);
        }}>
        下架
      </Button>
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
