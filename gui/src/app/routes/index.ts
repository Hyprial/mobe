/**
 * Decision record (GUI rework F, 2026-12-08; F-interfaces.md §2.3):
 * - The one list of route modules. Order is fixed so `available` hooks run in the same order every render.
 */
import { agentsModule } from './agents';
import { conversationsModule } from './conversations';
import { deviceModule } from './device';
import { feedModule } from './feed';
import { orgModule } from './org';
import { createRouteRegistry } from './registry';

export const ROUTE_MODULES = [conversationsModule, agentsModule, orgModule, deviceModule, feedModule] as const;

export const ROUTE_REGISTRY = createRouteRegistry(ROUTE_MODULES);

export { createRouteRegistry, type RouteRegistry } from './registry';
export type * from './types';
export { defineRouteModule } from './types';
