/**
 * The title row's 更多 menu in a direct conversation with another account's Agent (#1307). It reuses the `Menu`
 * primitive and dismisses like the model account row's menu.
 */
import { useEffect, useRef, useState } from 'react';
import { IconButton, Menu } from '../../../../components/primitives';

export function PeerMore({ onApply }: { readonly onApply: () => void }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return undefined;
    const onPointerDown = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      setOpen(false);
      root.current?.querySelector('button')?.focus();
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);
  return (
    <div ref={root} className="chat-view__more">
      <IconButton icon="dots-three" label="更多" expanded={open} onClick={() => setOpen(value => !value)} />
      {open && (
        <div className="chat-view__more-popover">
          <Menu label="更多" autoFocus items={[{ id: 'apply', label: '请它接待我加入服务群', onSelect: () => { setOpen(false); onApply(); } }]} />
        </div>
      )}
    </div>
  );
}
