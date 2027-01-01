import type { HistoryPage } from './message-read-api';

const RETRY_DELAYS = [2_000, 4_000, 8_000];

export type HistoryRefresh = 'history' | 'reset' | 'retry';

const priority: Record<HistoryRefresh, number> = { history: 0, reset: 1, retry: 2 };

type Completion = { readonly done: Promise<void>; readonly settle: () => void };

function completion(): Completion {
  let settle!: () => void;
  const done = new Promise<void>(resolve => { settle = resolve; });
  return { done, settle };
}

export function historyErrorCode(error: unknown): string | undefined {
  const code = error && typeof error === 'object' && 'code' in error ? error.code : undefined;
  return typeof code === 'string' ? code : undefined;
}

export function temporaryHistoryError(error: unknown): boolean {
  return ['DAEMON_UNAVAILABLE', 'BACKEND_UNAVAILABLE', 'REQUEST_TIMEOUT', 'NETWORK_ERROR']
    .some(code => code === historyErrorCode(error));
}

export class HistoryQueue {
  private generation = 0;
  private started = 0;
  private latestGrant = 0;
  private reading = false;
  private pending?: Completion & { kind: HistoryRefresh };
  private older?: Completion & { task: () => Promise<void> };
  private timer?: ReturnType<typeof setTimeout>;
  private attempts = 0;

  constructor(private readonly read: (kind: HistoryRefresh) => Promise<void>) {}

  beginAccess() {
    const generation = this.generation;
    const order = ++this.started;
    return {
      granted: () => {
        if (generation === this.generation) this.latestGrant = Math.max(this.latestGrant, order);
      },
      superseded: (error: unknown) => {
        const code = historyErrorCode(error);
        return order < this.latestGrant && (code === 'CONVERSATION_NOT_FOUND' || code === 'CONVERSATION_NOT_MEMBER');
      },
    };
  }

  observePages(current: () => boolean) {
    let last: ReturnType<HistoryQueue['beginAccess']> | undefined;
    return {
      read: async (request: () => Promise<HistoryPage>) => {
        const access = this.beginAccess();
        last = access;
        const page = await request();
        if (current() && page.recordAvailable !== false && page.pageCompleteness !== 'syncing') access.granted();
        return page;
      },
      superseded: (error: unknown) => last?.superseded(error) ?? false,
    };
  }

  observeRecheck(current: () => boolean, deny: (error: unknown) => void) {
    return () => {
      const access = this.beginAccess();
      return {
        current,
        granted: () => { if (current()) access.granted(); },
        denied: (error: unknown) => {
          if (!current() || access.superseded(error)) return false;
          deny(error);
          return true;
        },
      };
    };
  }

  clear(): void {
    this.generation += 1;
    this.reading = false;
    this.pending?.settle();
    this.older?.settle();
    this.pending = undefined;
    this.older = undefined;
    this.settled();
  }

  settled(): void {
    clearTimeout(this.timer);
    this.timer = undefined;
    this.attempts = 0;
  }

  async run(task: () => Promise<void>): Promise<void> {
    const generation = this.generation;
    this.reading = true;
    try {
      await task();
    } finally {
      if (generation === this.generation) {
        this.reading = false;
        void this.drain();
      }
    }
  }

  request(kind: HistoryRefresh): Promise<void> {
    if (kind === 'retry') this.settled();
    if (!this.pending) {
      this.pending = { ...completion(), kind };
    } else if (priority[kind] > priority[this.pending.kind]) {
      this.pending.kind = kind;
    }
    const { done } = this.pending;
    void this.drain();
    return done;
  }

  loadOlder(task: () => Promise<void>): Promise<void> {
    if (this.older) return this.older.done;
    this.older = { ...completion(), task };
    const { done } = this.older;
    void this.drain();
    return done;
  }

  retry(kind: HistoryRefresh): boolean {
    if (this.timer !== undefined) return true;
    const delay = RETRY_DELAYS[this.attempts];
    if (delay === undefined) return false;
    this.attempts += 1;
    this.timer = setTimeout(() => {
      this.timer = undefined;
      if (typeof document === 'undefined' || document.visibilityState !== 'hidden') {
        void this.request(kind);
      }
    }, delay);
    return true;
  }

  private async drain(): Promise<void> {
    if (this.reading) return;
    const pending = this.pending;
    const older = this.older;
    if (pending) {
      this.pending = undefined;
      try {
        await this.run(() => this.read(pending.kind));
      } finally {
        pending.settle();
      }
    } else if (older) {
      this.older = undefined;
      try {
        await this.run(older.task);
      } finally {
        older.settle();
      }
    }
  }
}
