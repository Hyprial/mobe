import { useId } from 'react';
import { Chip, Field } from '../../../../components/primitives';
import './members.css';

interface MemberCheckboxProps {
  readonly label: string;
  readonly checked: boolean;
  readonly disabled: boolean;
  readonly onChange: (checked: boolean) => void;
}

/** Selection is local until the user submits the group form. */
export function MemberCheckbox({ label, checked, disabled, onChange }: MemberCheckboxProps) {
  return (
    <label className="member-choice__target">
      <input type="checkbox" aria-label={label} checked={checked} disabled={disabled}
        onChange={event => onChange(event.currentTarget.checked)} />
    </label>
  );
}

interface SelectionProps {
  readonly query: string;
  readonly selected: readonly { readonly id: string; readonly label: string }[];
  readonly locked: boolean;
  readonly onSearch?: (value: string) => void;
  readonly onToggle: (id: string, checked: boolean) => void;
}

export function MemberSelection({ query, selected, locked, onSearch, onToggle }: SelectionProps) {
  const searchId = useId();
  return <>
    {onSearch && (
      <Field htmlFor={searchId} label="搜索成员">
        <input id={searchId} type="search" value={query} disabled={locked}
          placeholder="按名称、属主或设备搜索" onChange={event => onSearch(event.target.value)} />
      </Field>
    )}
    <section className="member-choice__selected" aria-label="已选成员">
      <span className="member-choice__selected-count" role="status">已选 {selected.length} 位</span>
      {selected.length > 0 && (
        <div className="member-choice__chips">
          {selected.map(item => (
            <Chip key={item.id} label={item.label} onRemove={locked ? undefined : () => onToggle(item.id, false)} />
          ))}
        </div>
      )}
    </section>
  </>;
}
