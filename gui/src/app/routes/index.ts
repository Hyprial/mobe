/**
 * Decision record (GUI rework F, 2026-12-08; F-interfaces.md §2.3; critic-486 m5, 2026-12-09):
 * - The one list of route modules. Order is fixed so `available` hooks run in the same order every render.
 * - `createRouteRegistry` merges the route modules into one lookup per slot kind and records which module owns
 *   each key. It lives in this file, the module's public entry, since critic-486 m5: the directory had eight
 *   files where the layout limit allows seven. A key offered by two modules is a wiring error: merging throws,
 *   and the registry test fails on it.
 * - `popoverGates` names the page each popover is gated on: its `gatedBy`, else the page of the same name; a
 *   popover named like no page and declaring none has no entry and is never gated.
 * - The registry stores owners, not renderers bound to state; the shell looks up the owner and calls its
 *   renderer with that module's own ports. Every owner it stores is a defined module id: the tables never hold
 *   `undefined`, which is what lets the shell read a page's owner with a plain lookup.
 */
import { GUI_PAGES, type GuiPage, type ObjectPanelSubject, type ShellPopover } from '../../state/routes';
import { agentsModule } from './agents';
import { conversationsModule } from './conversations';
import { deviceModule } from './device';
import { feedModule } from './feed';
import { orgModule } from './org';
import type { RouteModule, RouteModuleId, SidebarSlotName } from './types';

export const ROUTE_MODULES = [conversationsModule, agentsModule, orgModule, deviceModule, feedModule] as const;

export interface RouteRegistry {
  readonly modules: Readonly<Partial<Record<RouteModuleId, RouteModule>>>;
  readonly pages: Readonly<Partial<Record<GuiPage, RouteModuleId>>>;
  readonly available: Readonly<Partial<Record<GuiPage, RouteModuleId>>>;
  readonly popovers: Readonly<Partial<Record<ShellPopover, RouteModuleId>>>;
  readonly popoverGates: Readonly<Partial<Record<ShellPopover, GuiPage>>>;
  readonly panels: Readonly<Partial<Record<ObjectPanelSubject['kind'], RouteModuleId>>>;
  readonly sidebar: Readonly<Partial<Record<SidebarSlotName, RouteModuleId>>>;
  readonly objectOrgPill: RouteModuleId | null;
}

function claim<K extends string>(
  table: Partial<Record<K, RouteModuleId>>,
  slot: string,
  keys: readonly K[],
  owner: RouteModuleId,
): void {
  for (const key of keys) {
    const existing = table[key];
    if (existing && existing !== owner) {
      throw new Error(`route slot ${slot}.${key} is offered by both ${existing} and ${owner}`);
    }
    table[key] = owner;
  }
}

function keysOf<K extends string>(record: Partial<Record<K, unknown>> | undefined): K[] {
  return record ? (Object.keys(record) as K[]).filter((key) => record[key] !== undefined) : [];
}

export function createRouteRegistry(modules: readonly RouteModule[]): RouteRegistry {
  const byId: Partial<Record<RouteModuleId, RouteModule>> = {};
  const pages: Partial<Record<GuiPage, RouteModuleId>> = {};
  const available: Partial<Record<GuiPage, RouteModuleId>> = {};
  const popovers: Partial<Record<ShellPopover, RouteModuleId>> = {};
  const popoverGates: Partial<Record<ShellPopover, GuiPage>> = {};
  const panels: Partial<Record<ObjectPanelSubject['kind'], RouteModuleId>> = {};
  const sidebar: Partial<Record<SidebarSlotName, RouteModuleId>> = {};
  let objectOrgPill: RouteModuleId | null = null;
  for (const module of modules) {
    if (byId[module.id]) throw new Error(`route module ${module.id} is registered twice`);
    byId[module.id] = module;
    claim(pages, 'pages', keysOf(module.pages), module.id);
    claim(available, 'available', keysOf(module.available), module.id);
    claim(popovers, 'popovers', keysOf(module.popovers), module.id);
    for (const popover of keysOf(module.popovers)) {
      const slot = module.popovers?.[popover];
      const gate = (typeof slot === 'object' ? slot.gatedBy : undefined)
        ?? (GUI_PAGES as readonly string[]).find((page) => page === popover) as GuiPage | undefined;
      if (gate) popoverGates[popover] = gate;
    }
    claim(panels, 'panels', keysOf(module.panels), module.id);
    claim(sidebar, 'sidebar', keysOf(module.sidebar), module.id);
    if (module.objectOrgPill) {
      if (objectOrgPill) throw new Error(`route slot objectOrgPill is offered by both ${objectOrgPill} and ${module.id}`);
      objectOrgPill = module.id;
    }
  }
  for (const page of keysOf(available)) {
    if (available[page] !== pages[page]) {
      throw new Error(`route slot available.${page} belongs to ${available[page]} but the page belongs to ${pages[page] ?? 'nobody'}`);
    }
  }
  return { modules: byId, pages, available, popovers, popoverGates, panels, sidebar, objectOrgPill };
}

export const ROUTE_REGISTRY = createRouteRegistry(ROUTE_MODULES);

export type * from './types';
export { defineRouteModule, popoverRender } from './types';
