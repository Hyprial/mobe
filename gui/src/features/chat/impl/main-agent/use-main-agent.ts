/**
 * Decision record (main-agent line S3a, 2026-12-20; journey A1):
 * - One read of `agent.list` per connection serves the sidebar slot, the recents filter and the main Agent's
 *   conversation, so they never disagree on which Agent is main. The store is keyed by the connection's
 *   `AgentsApi` and the session actor and generation, so a principal change or relogin reads afresh even when
 *   the connection keeps its `AgentsApi`.
 * - The rows come from the agents feature's shared directory store (#1544), which rereads on the daemon's change
 *   notices; this store has no timer. Without notices it asks for the ten-second poll it always had.
 * - A new subscriber (for example the main Agent's conversation opening after its 运行 settings changed) reads again.
 * - For a main Agent without a preferred harness each directory answer also reads its cell (`agent.cell.get` by agent
 *   id) to decide the harness prompt. Publish the identity while the first cell read is pending so other
 *   Agents can accept input immediately. A newer directory answer supersedes an outstanding cell read.
 * - A failed first read is an error the slot can retry. Later failures retain the identity, withdraw stale
 *   stop guidance and keep a setup visit behind a retry until a successful start is observed.
 * - Without the `agent.list` port, or without a trusted session, the state is `unavailable`.
 */
import { useEffect, useSyncExternalStore } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { agentDirectoryOf, type AgentDirectoryStore, type AgentsApi } from '../../../agents';
import { mainAgentOf, mainRowOf, type MainAgent, type MainAgentCell } from './main-agent';

export type MainAgentState =
  | { readonly status: 'unavailable' }
  | { readonly status: 'loading'; readonly target?: Pick<MainAgent, 'uri' | 'agentId'> }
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
  private refreshing: Promise<void> | null = null;
  private deriving = false;
  private seen: unknown;
  private leave: (() => void) | undefined;

  constructor(private readonly api: AgentsApi, private readonly directory: AgentDirectoryStore) {}

  getSnapshot = () => this.state;

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    if (this.listeners.size === 1) this.leave = this.directory.subscribe(this.take, POLL_MS);
    return () => {
      if (this.listeners.delete(listener) && !this.listeners.size) this.leave?.();
    };
  };

  refresh = (): Promise<void> => this.refreshing ??= this.directory.refresh().finally(() => { this.refreshing = null; });

  retry = () => {
    if (this.state.status !== 'ready') this.set(LOADING);
    void this.refresh();
  };

  private take = () => { void this.derive(); };

  private async derive(): Promise<void> {
    if (this.deriving) return;
    this.deriving = true;
    try {
      for (let answer = this.directory.getSnapshot(); answer !== this.seen; answer = this.directory.getSnapshot()) {
        this.seen = answer;
        if (answer.status === 'loading') continue;
        if (answer.error !== undefined) {
          if (this.state.status !== 'ready') this.set({ status: 'error' });
          else if (this.state.agent.stopped || this.state.agent.setup) {
            const agent = this.state.agent;
            this.set({ status: 'ready', agent: { ...agent, stopped: null, setup: agent.setup ? 'check' : null } });
          }
          continue;
        }
        const row = mainRowOf(answer.rows);
        let cell: MainAgentCell | null = null;
        if (row?.agentId && !row.preferredHarness && this.api.cellGet) {
          if (this.state.status !== 'ready') {
            this.set({ status: 'loading', target: { agentId: row.agentId, uri: row.uri } });
          }
          cell = await this.api.cellGet(row.agentId).then(result => result.cell, () => null);
        }
        if (answer !== this.directory.getSnapshot()) continue;
        const agent = mainAgentOf(answer.rows, cell, this.state.status === 'ready' ? this.state.agent : undefined);
        this.set(agent ? { status: 'ready', agent } : { status: 'missing' });
      }
    } finally {
      this.deriving = false;
    }
  }

  private set(next: MainAgentState) {
    if (JSON.stringify(next) === JSON.stringify(this.state)) return;
    this.state = next;
    this.listeners.forEach(listener => listener());
  }
}

const STORES = new WeakMap<AgentsApi, Map<string, MainAgentStore>>();

function storeOf(api: AgentsApi | undefined, session: string): MainAgentStore | undefined {
  const directory = agentDirectoryOf(api);
  if (!api || !directory) return undefined;
  let sessions = STORES.get(api);
  if (!sessions) STORES.set(api, (sessions = new Map()));
  let store = sessions.get(session);
  if (!store) {
    sessions.clear();
    sessions.set(session, (store = new MainAgentStore(api, directory)));
  }
  return store;
}

const noSubscription = () => () => {};
const unavailable = () => UNAVAILABLE;

export function useMainAgent(capabilities: GuiCapabilities, enabled = true): MainAgentRead {
  const session = capabilities.chatSession;
  const store = enabled && session?.actor ? storeOf(capabilities.agents, JSON.stringify([session.actor, session.generation])) : undefined;
  const state = useSyncExternalStore(store?.subscribe ?? noSubscription, store?.getSnapshot ?? unavailable);
  useEffect(() => { void store?.refresh(); }, [store]);
  return store ? { ...state, retry: store.retry } : state;
}
