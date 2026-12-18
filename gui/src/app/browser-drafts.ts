import { TabDrafts } from '../features/chat-channels';
import type { BackendTransition, BrowserSession } from './backend';

type Identity = Pick<BrowserSession, 'driver' | 'phase' | 'principal'> & {
  catalog: Pick<BrowserSession['catalog'], 'backendEpoch'>;
};

export class BrowserDrafts {
  private current?: TabDrafts;

  constructor(private readonly storage: Storage, private resume: boolean) {
    if (!resume) this.clear();
  }

  connect({ driver, phase, principal, catalog }: Identity) {
    this.leave();
    const { owner, actor, node } = principal;
    if (driver !== 'daemon' || phase !== 'ready' || !owner || !actor || !node || !catalog.backendEpoch) {
      this.clear();
      return undefined;
    }
    const scope = JSON.stringify([owner, actor, node, catalog.backendEpoch]);
    const store = new TabDrafts(this.storage, scope, this.resume);
    this.current = store;
    this.resume = true;
    return { owner, store };
  }

  change(reason: BackendTransition): void {
    if (reason === 'reconnect') this.leave();
    else this.clear();
  }

  leave(): void {
    this.current?.retire(false);
    this.current = undefined;
  }

  clear(): void {
    this.resume = false;
    if (this.current) this.current.retire(true);
    else TabDrafts.clear(this.storage);
    this.current = undefined;
  }
}

export function browserDrafts() {
  try {
    const navigation = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined;
    const launch = new URLSearchParams(window.location.hash.slice(1)).has('grant');
    return new BrowserDrafts(window.sessionStorage, navigation?.type === 'reload' && !launch);
  } catch {
    return undefined;
  }
}
