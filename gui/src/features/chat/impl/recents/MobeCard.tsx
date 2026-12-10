/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §3.2 R8, §4.3 #7, layer D):
 * - The sidebar mobe card shows the mobe avatar and name only and is intentionally non-interactive until a built-in
 *   mobe identity is defined in the contract (owner decision #7, R8).
 * - Renders no button, link or click handler so it never advertises a dead action.
 */
import { Avatar, defaultMobeLook } from '../../../../components/avatar';
import './recents.css';

export function MobeCard() {
  return (
    <div className="mobe-card" data-mobe-card="true">
      <Avatar
        subject={{ kind: 'agent', name: 'mobe', look: defaultMobeLook('mobe') }}
        size={56}
        decorative
      />
      <span className="mobe-card__name">mobe</span>
    </div>
  );
}
