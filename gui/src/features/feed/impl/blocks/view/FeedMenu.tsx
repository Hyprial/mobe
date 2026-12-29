import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { Button, Icon, Menu, type MenuItem } from '../../../../../components/primitives';

type Props = {
  label: string;
  onOverlayOpen?: () => () => void;
  items: readonly MenuItem[];
  bookmark?: { saved?: boolean; pending: boolean };
};

export function FeedMenu({ label, items, bookmark, onOverlayOpen }: Props) {
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menuId = useId();
  const [open, setOpen] = useState(false);
  const expanded = open && !bookmark?.pending;
  useLayoutEffect(() => expanded ? onOverlayOpen?.() : undefined, [expanded, onOverlayOpen]);
  const close = () => {
    setOpen(false);
    trigger.current?.focus({ preventScroll: true });
  };

  useEffect(() => {
    if (!expanded) return;
    const dismiss = (event: Event) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('pointerdown', dismiss);
    document.addEventListener('focusin', dismiss);
    return () => {
      document.removeEventListener('pointerdown', dismiss);
      document.removeEventListener('focusin', dismiss);
    };
  }, [expanded]);

  return (
    <div ref={root} className="feed-filter" onClick={event => event.stopPropagation()}
      onKeyDown={event => {
        if (!expanded || event.key !== 'Escape') return;
        event.preventDefault();
        event.stopPropagation();
        close();
      }}>
      <Button ref={trigger} variant={bookmark ? 'ghost' : 'secondary'} size="sm"
        className={bookmark ? 'feed-card__menu' : 'feed-filter__trigger'}
        aria-label={label} aria-expanded={expanded} aria-haspopup="menu"
        aria-description={bookmark?.saved !== undefined ? (bookmark.saved ? '已收藏' : '未收藏') : undefined}
        disabled={bookmark?.pending} aria-controls={expanded ? menuId : undefined}
        onClick={() => setOpen(value => !value)}>
        {bookmark ? <Icon name="dots-three" /> : <>{label}<Icon name="caret-down" size="sm" /></>}
      </Button>
      {expanded ? (
        <div id={menuId} className="feed-filter__popover">
          <Menu label={label} autoFocus items={items.map(item => ({
            ...item, onSelect: () => {
              close();
              item.onSelect();
            },
          }))} />
        </div>
      ) : null}
    </div>
  );
}
