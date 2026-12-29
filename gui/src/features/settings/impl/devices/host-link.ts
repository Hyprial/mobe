/**
 * Decision record (#1487, 2026-12-20; owner phone feedback):
 * - A composition that reaches its daemon through a paired computer (the phone) hands the shell a host link: the
 *   computer it is connected to, the other paired computers, and the actions switch, add and disconnect. The
 *   device entry draws it; there is no connection bar above the home screen.
 * - The port is one store per composition root. The root publishes snapshots into it; the capabilities object that
 *   carries it does not change when the connection state does, so the chat controller keyed by that object stays.
 * - A composition without a paired computer (desktop, web) has no host link and draws nothing for it.
 */
import { useSyncExternalStore } from 'react';

export interface HostLinkHost {
  readonly targetHost: string;
  readonly label: string;
}

export interface HostLinkSnapshot {
  readonly current: HostLinkHost;
  readonly others: readonly HostLinkHost[];
  readonly singleTarget?: boolean;
  readonly busy: boolean;
}

export interface HostLinkActions {
  readonly switchTo: (targetHost: string) => void;
  readonly addComputer: () => void;
  readonly disconnect: () => void;
}

export interface HostLinkPort extends HostLinkActions {
  readonly subscribe: (listener: () => void) => () => void;
  readonly getSnapshot: () => HostLinkSnapshot | null;
}

export interface HostLinkStore extends HostLinkPort {
  readonly publish: (next: HostLinkSnapshot | null) => void;
}

/** One host-link store; `actions` is read at call time so the root may hand in its latest handlers. */
export function createHostLinkStore(actions: () => HostLinkActions): HostLinkStore {
  let snapshot: HostLinkSnapshot | null = null;
  const listeners = new Set<() => void>();
  return Object.freeze({
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    getSnapshot: () => snapshot,
    publish: (next: HostLinkSnapshot | null) => {
      snapshot = next;
      for (const listener of [...listeners]) listener();
    },
    switchTo: (targetHost: string) => actions().switchTo(targetHost),
    addComputer: () => actions().addComputer(),
    disconnect: () => actions().disconnect(),
  });
}

const noSubscription = () => () => {};
const noSnapshot = () => null;

export function useHostLink(port: HostLinkPort | undefined): HostLinkSnapshot | null {
  return useSyncExternalStore(port?.subscribe ?? noSubscription, port?.getSnapshot ?? noSnapshot);
}
