/**
 * Decision record (main-agent line S3a, 2026-12-20; journey A1):
 * - One read of `agent.list` per connection serves the sidebar slot, the recents filter and the main Agent's
 *   conversation, so they never disagree on which Agent is main. The store is keyed by the connection's
 *   `AgentsApi` and the session actor and generation, so a principal change or relogin reads afresh even when
 *   the connection keeps its `AgentsApi`.
 * - A new subscriber (for example the main Agent's conversation opening after its 运行 settings changed) reads
 *   again; while anything is subscribed the list is re-read every ten seconds when the page is visible.
 * - For a main Agent without a preferred harness the same refresh reads its cell (`agent.cell.get` by agent id) to
 *   decide the harness prompt. During setup a failed read offers a retry without guessing the configuration.
 * - A failed first read is an error the slot can retry. A failed later read keeps the last known identity.
 * - Without the `agent.list` port, or without a trusted session, the state is `unavailable`.
 */
import { useEffect, useSyncExternalStore } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import type { AgentsApi } from '../../../agents';
import { mainAgentOf, mainRowOf, type MainAgent } from './main-agent';

export type MainAgentState =
  | { readonly status: 'unavailable' }
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly agent: MainAgent }
  | { readonly status: 'missing' }
  | { readonly status: 'error' };

export type MainAgentRead = MainAgentState & { readonly retry?: () => void };

const POLL_MS = 10_000;
const UNAVAILABLE: MainAgentState = { status: 'unavailable' };
const LOADING: MainAgentState = { status: 'loading' };

class MainAgentStore {
  private state: MainAgentState = LOADING;
  private readonly listeners = new Set<() => void>();
  private reading: Promise<void> | null = null;
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor(private readonly api: AgentsApi) {}

  private async read(): Promise<MainAgentState> {
    const rows = await this.api.list!();
    const row = mainRowOf(rows);
    if (!row) return { status: 'missing' };
    const cell = !row.preferredHarness && row.agentId && this.api.cellGet
      ? await this.api.cellGet(row.agentId).then(result => result.cell, () => null)
      : null;
    const agent = mainAgentOf(rows, cell, this.state.status === 'ready' ? this.state.agent : undefined);
    return agent ? { status: 'ready', agent } : { status: 'missing' };
  }

  getSnapshot = () => this.state;

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
      if (!this.listeners.size) clearTimeout(this.timer);
    };
  };

  refresh = (): Promise<void> => {
    if (this.reading) return this.reading;
    clearTimeout(this.timer);
    this.reading = this.read().then(next => this.set(next), () => {
      if (this.state.status !== 'ready') this.set({ status: 'error' });
      else if (this.state.agent.stopped || this.state.agent.setup) {
        const agent = this.state.agent;
        this.set({ status: 'ready', agent: { ...agent, stopped: null, setup: agent.setup ? 'check' : null } });
      }
    }).finally(() => {
      this.reading = null;
      this.schedule();
    });
    return this.reading;
  };

  retry = () => {
    if (this.state.status !== 'ready') this.set(LOADING);
    void this.refresh();
  };

  private schedule() {
    clearTimeout(this.timer);
    if (!this.listeners.size) return;
    this.timer = setTimeout(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') this.schedule();
      else void this.refresh();
    }, POLL_MS);
  }

  private set(next: MainAgentState) {
    const same = next.status === this.state.status && (next.status !== 'ready' || this.state.status !== 'ready'
      || JSON.stringify(next.agent) === JSON.stringify(this.state.agent));
    if (same) return;
    this.state = next;
    this.listeners.forEach(listener => listener());
  }
}

const STORES = new WeakMap<AgentsApi, Map<string, MainAgentStore>>();

function storeOf(api: AgentsApi | undefined, session: string): MainAgentStore | undefined {
  if (!api?.list) return undefined;
  let sessions = STORES.get(api);
  if (!sessions) STORES.set(api, (sessions = new Map()));
  let store = sessions.get(session);
  if (!store) {
    sessions.clear();
    sessions.set(session, (store = new MainAgentStore(api)));
  }
  return store;
}

const noSubscription = () => () => {};
const unavailable = () => UNAVAILABLE;

export function useMainAgent(capabilities: GuiCapabilities): MainAgentRead {
  const session = capabilities.chatSession;
  const store = session?.actor ? storeOf(capabilities.agents, JSON.stringify([session.actor, session.generation])) : undefined;
  const state = useSyncExternalStore(store?.subscribe ?? noSubscription, store?.getSnapshot ?? unavailable);
  useEffect(() => { void store?.refresh(); }, [store]);
  return store ? { ...state, retry: store.retry } : state;
}
