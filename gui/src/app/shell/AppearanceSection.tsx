/**
 * Decision record (GUI rework F, 2026-12-08; D8, owner item 27):
 * - 外观 under 用户设置 offers 浅色 / 深色 / 跟随系统 and writes the same theme state as the toolbar toggle.
 * - The choice is stored on this machine only; there is no account-sync footer.
 * - P4 moves this section into the new settings view; it stays a shell component because the theme is shell
 *   state.
 */
import { ModuleSection } from '../../components/primitives';
import { useTheme, type ThemePreference } from '../theme';

const OPTIONS: readonly { readonly id: ThemePreference; readonly label: string }[] = [
  { id: 'light', label: '浅色' },
  { id: 'dark', label: '深色' },
  { id: 'system', label: '跟随系统' },
];

export function AppearanceSection() {
  const { preference, setPreference } = useTheme();
  return (
    <ModuleSection title="外观">
      <div role="radiogroup" aria-label="外观" className="app-appearance">
        {OPTIONS.map((option) => (
          <label key={option.id} className="app-appearance__option">
            <input
              type="radio"
              name="mobe-appearance"
              value={option.id}
              checked={preference === option.id}
              onChange={() => setPreference(option.id)}
            />
            <span>{option.label}</span>
          </label>
        ))}
      </div>
    </ModuleSection>
  );
}
