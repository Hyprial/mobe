/*
 * Decision record (dev tools seam, PR 4a, 2026-11-14; re-expressed over
 * #2727):
 * - The scenario browser is a fixture-only tool. It reads the preview store
 *   itself and is handed to the floating tool layer as a component, so the
 *   layer never imports scenario data. Markup and the URL mirror are the ones
 *   #2727 rendered inside DevPreviewApp.
 * - Retired surfaces (GUI rework F-d1, 2026-12-08): the "当前旅程 / 归档场景"
 *   tabs and the two account/initialisation presets previewed the deleted
 *   first-run wizard and start page. The browser now shows the archived
 *   scenario selectors of the remaining pages only. The scope contribution held
 *   the selected tab; it is now a pass-through that remains only because the
 *   layer contract requires a scope component.
 */
import { useSyncExternalStore, type ReactNode } from 'react';
import { ArchivedScenarios } from '../../archive/ArchivedScenarios';
import { encodeFixtureId, getDevPreviewStore } from './preview-store';

export function FixtureScenarioScope({ children }: { readonly children: ReactNode }) {
  return <>{children}</>;
}

export function FixtureScenarioBrowser() {
  const devStore = getDevPreviewStore();
  const scenario = useSyncExternalStore(
    devStore.subscribeScenario,
    devStore.getScenario,
  );
  return <ArchivedScenarios scenario={scenario} encodeScenario={encodeFixtureId} />;
}
