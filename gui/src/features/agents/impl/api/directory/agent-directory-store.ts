/**
 * Decision record (#1544, 2026-12-21; design gui-polls-and-write-locks §A.3, §A.4):
 * - One store per `AgentsApi` holds the `agent.list` answer for every consumer. It runs while something subscribes.
 * - With a change watch (the daemon.subscribe stream), each `changed` notice causes one read. Notices within 50 ms
 *   share it, and any number of them during a read cause exactly one more, because that read may predate the change.
 * - The opening `reset` is itself such a notice, so the first read waits for it, at most 250 ms, instead of reading twice.
 * - Without a watch, while the stream is lost, or after a failed read, the list is polled at the shortest interval its
 *   consumers ask for, and a consumer that joins reads at once. A read that succeeds while the stream is live ends it.
 * - While the stream is live and the page visible, a safety reread runs 60 s after the last read. It is temporary: a
 *   later change removes it once the acceptance run shows it never finds anything. Nothing is read while hidden.
 * - Each safety reread is compared with the last read a notice caused, and the page event `mobe:agent-directory-check`
 *   carries the URIs that differ (empty when none), so an acceptance run can record both checks and misses. The
 *   comparison is over the rows this page shows, without `homeMtimeMs`, which changes outside the daemon. A difference
 *   is announced only if no notice explains it within two seconds. A retry of a failed notice read counts as that read.
 * - A failed read keeps the last rows; it is an error state only when nothing has been read yet.
 * - The snapshot marks the first completion (success or failure) until the last subscriber leaves.
 *   `reload` after a failure keeps the rows and marks the snapshot as retrying until its result arrives. Automatic
 *   reads leave the failure as it is, so a lasting failure does not blink on every poll.
 */
import type { AgentDirectoryRow, AgentsApi } from '../index';

export type AgentDirectoryWatch = (notify: (kind: 'changed' | 'lost') => void) => () => void;

export interface AgentDirectorySnapshot {
  readonly status: 'unwired' | 'loading' | 'ready' | 'error';
  readonly rows: readonly AgentDirectoryRow[];
  readonly hasCompletedRead: boolean;
  readonly error?: string;
  readonly retrying?: boolean;
}

const COALESCE_MS = 50;
const FIRST_NOTICE_MS = 250;
const SAFETY_MS = 60_000;
const EXPLAIN_MS = 2000;
const LOADING: AgentDirectorySnapshot = { status: 'loading', rows: [], hasCompletedRead: false };

type Cause = 'notice' | 'safety' | 'other';
type Timer = ReturnType<typeof setTimeout> | undefined;

function changedRows(before: readonly AgentDirectoryRow[], after: readonly AgentDirectoryRow[]): string[] {
  const facts = (rows: readonly AgentDirectoryRow[]) => new Map(
    rows.map(row => [row.uri, JSON.stringify({ ...row, homeMtimeMs: null })]),
  );
  const [old, next] = [facts(before), facts(after)];
  return [...new Set([...old.keys(), ...next.keys()])].filter(uri => old.get(uri) !== next.get(uri));
}

export class AgentDirectoryStore {
  private snapshot: AgentDirectorySnapshot = LOADING;
  private readonly consumers = new Map<() => void, number>();
  private unwatch: (() => void) | undefined;
  private live = false;
  private failed = false;
  private opening = false;
  private noticed = false;
  private owed = false;
  private again = false;
  private run = 0;
  private reading: Promise<void> | undefined;
  private timer: Timer;
  private explain: Timer;
  private baseline: readonly AgentDirectoryRow[] | undefined;

  constructor(private readonly list: NonNullable<AgentsApi['list']>, private readonly watch?: AgentDirectoryWatch) {}

  getSnapshot = () => this.snapshot;

  subscribe = (listener: () => void, pollMs: number) => {
    this.consumers.set(listener, pollMs);
    if (this.consumers.size === 1) this.start();
    else if (!this.live || this.failed) void this.refresh();
    return () => {
      if (this.consumers.delete(listener) && !this.consumers.size) this.stop();
    };
  };

  /** Shares a read already under way or the first one still waiting for the stream. */
  refresh = (): Promise<void> => this.reading ?? (this.opening ? Promise.resolve() : this.read('other'));

  /** Reads again even if one is under way, because the caller just changed something. */
  reload = () => {
    if (!this.consumers.size) return;
    this.set({
      status: 'loading', rows: this.snapshot.rows, hasCompletedRead: this.snapshot.hasCompletedRead,
      retrying: this.failed || undefined,
    });
    if (this.reading) this.again = true;
    else void this.read('other');
  };

  private start() {
    this.run += 1;
    this.snapshot = LOADING;
    this.noticed = this.owed = this.again = this.failed = false;
    this.opening = this.watch !== undefined;
    this.reading = undefined;
    document.addEventListener('visibilitychange', this.schedule);
    this.timer = undefined;
    this.unwatch = this.watch?.(this.notice);
    if (!this.watch) void this.read('other');
    else if (!this.live) this.timer = setTimeout(() => void this.read('other'), FIRST_NOTICE_MS);
  }

  private stop() {
    this.run += 1;
    this.snapshot = LOADING;
    clearTimeout(this.timer);
    clearTimeout(this.explain);
    document.removeEventListener('visibilitychange', this.schedule);
    this.unwatch?.();
    this.unwatch = this.baseline = undefined;
    this.live = false;
  }

  private notice = (kind: 'changed' | 'lost') => {
    clearTimeout(this.explain);
    this.live = kind === 'changed';
    if (this.live) this.noticed = true;
    if (!this.reading) this.schedule();
  };

  private schedule = () => {
    clearTimeout(this.timer);
    if (!this.consumers.size || this.reading || document.visibilityState === 'hidden') return;
    const [cause, delay]: [Cause, number] = this.noticed ? ['notice', COALESCE_MS]
      : this.live && !this.failed ? ['safety', SAFETY_MS]
        : ['other', Math.min(...this.consumers.values())];
    this.timer = setTimeout(() => void this.read(cause), delay);
  };

  private read(cause: Cause): Promise<void> {
    clearTimeout(this.timer);
    const run = this.run;
    const because: Cause = this.noticed || this.owed ? 'notice' : cause;
    this.noticed = this.again = this.opening = false;
    const reading = this.list().then(rows => {
      if (run !== this.run) return;
      if (this.again) return;
      this.failed = this.owed = false;
      this.compare(because, rows);
      this.set({ status: 'ready', rows, hasCompletedRead: true });
    }, (error: unknown) => {
      if (run !== this.run) return;
      if (this.again) return;
      this.failed = true;
      this.owed = because === 'notice';
      this.set({
        status: this.snapshot.status === 'ready' ? 'ready' : 'error', rows: this.snapshot.rows,
        hasCompletedRead: true,
        error: error instanceof Error ? error.message : String(error),
      });
    }).finally(() => {
      if (run !== this.run) return;
      this.reading = undefined;
      if (this.again) void this.read(because === 'notice' ? 'notice' : 'other');
      else this.schedule();
    });
    return this.reading = reading;
  }

  private compare(cause: Cause, rows: readonly AgentDirectoryRow[]) {
    const before = this.baseline;
    if (cause === 'notice') this.baseline = rows;
    if (cause !== 'safety' || !before || this.noticed) return;
    const changed = changedRows(before, rows);
    this.explain = setTimeout(() => {
      this.baseline = rows;
      window.dispatchEvent(new CustomEvent('mobe:agent-directory-check', { detail: { changed } }));
    }, EXPLAIN_MS);
  }

  private set(next: AgentDirectorySnapshot) {
    this.snapshot = next;
    for (const listener of [...this.consumers.keys()]) listener();
  }
}

const WATCHES = new WeakMap<AgentsApi, AgentDirectoryWatch>();
const STORES = new WeakMap<AgentsApi, AgentDirectoryStore>();

/** Ties an API to its connection's change notices; without a watch its directory polls. */
export function followAgentDirectory<T extends AgentsApi>(api: T, watch: AgentDirectoryWatch | undefined): T {
  if (watch) WATCHES.set(api, watch);
  return api;
}

export function agentDirectoryOf(api: AgentsApi | undefined): AgentDirectoryStore | undefined {
  if (!api?.list) return undefined;
  let store = STORES.get(api);
  if (!store) STORES.set(api, (store = new AgentDirectoryStore(async () => api.list!(), WATCHES.get(api))));
  return store;
}
