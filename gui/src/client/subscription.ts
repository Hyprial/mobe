/**
 * daemon.subscribe uses a strict SSE profile, not a general event source. Split
 * bytes before decoding to bound unfinished frames and preserve split UTF-8.
 * Each connection owns one decoder; a protocol error invalidates it. A null
 * result is a complete heartbeat, not a change or a sequence number.
 * An agents frame (#1543) arrives only on a stream opened with params.agents,
 * which the backend connection sends for the agent directory (#1544). A groups
 * frame (#1892) is the same for the group list and params.groups.
 */

type CatalogState = {
  readonly seq: number;
  readonly epoch: string;
  readonly phase: 'bootstrap' | 'restoring' | 'serving' | 'reconciled';
};

export type SubscriptionNotice = CatalogState & (
  | { readonly type: 'catalog' }
  | { readonly type: 'agents' | 'groups' }
  | { readonly type: 'history'; readonly conversationId: string; readonly version: string }
  | { readonly type: 'reset'; readonly reason: 'open' | 'gap' | 'overflow' | 'resync' | 'expiry' }
);

function invalid(): never {
  throw new Error('Invalid subscription frame');
}

export class SubscriptionDecoder {
  readonly #bytes = new Uint8Array(4096);
  readonly #decoder = new TextDecoder('utf-8', { fatal: true });
  #length = 0;
  #lineStart = 0;
  #expected = 1;

  constructor(private readonly conversationId?: string) {}

  *push(chunk: Uint8Array): Generator<SubscriptionNotice | null> {
    for (const byte of chunk) {
      if (this.#length === this.#bytes.length) invalid();
      this.#bytes[this.#length++] = byte;
      if (byte !== 10) continue;
      const end = this.#length - (this.#bytes[this.#length - 2] === 13 ? 2 : 1);
      if (end !== this.#lineStart) {
        this.#lineStart = this.#length;
        continue;
      }
      const event = this.#parse(this.#bytes.subarray(0, end));
      this.#length = this.#lineStart = 0;
      yield event;
    }
  }

  finish(): void {
    if (this.#length !== 0) invalid();
  }

  #parse(bytes: Uint8Array): SubscriptionNotice | null {
    let value: unknown;
    let event: string;
    try {
      const text = this.#decoder.decode(bytes).replaceAll('\r\n', '\n');
      if (text === ': ping\n' && this.#expected > 1) return null;
      const lines = /^event: (catalog|history|reset|agents|groups)\ndata: ([^\r\n]+)\n$/.exec(text);
      if (!lines) return invalid();
      event = lines[1];
      value = JSON.parse(lines[2]);
    } catch {
      return invalid();
    }
    if (!value || typeof value !== 'object' || Array.isArray(value)) invalid();
    const row = value as Record<string, unknown>;
    const { type, seq, epoch, phase } = row;
    if (type !== event || seq !== this.#expected || !Number.isSafeInteger(seq)
      || typeof epoch !== 'string' || !epoch
      || (phase !== 'bootstrap' && phase !== 'restoring' && phase !== 'serving' && phase !== 'reconciled')) invalid();
    if (seq === 1 && type !== 'reset') invalid();
    const size = Object.keys(row).length;
    this.#expected++;
    if ((type === 'catalog' || type === 'agents' || type === 'groups') && size === 4) return { type, seq, epoch, phase };
    if (type === 'history' && size === 6) {
      const { conversationId, version } = row;
      if (!this.conversationId || conversationId !== this.conversationId || typeof version !== 'string' || !version) invalid();
      return { type, seq, epoch, phase, conversationId, version };
    }
    if (type === 'reset' && size === 5) {
      const { reason } = row;
      if (reason !== 'open' && reason !== 'gap' && reason !== 'overflow' && reason !== 'resync' && reason !== 'expiry') invalid();
      if ((seq === 1) !== (reason === 'open')) invalid();
      return { type, seq, epoch, phase, reason };
    }
    return invalid();
  }
}

type StreamEnd = 'disconnected' | 'refused';

export interface SubscriptionOptions {
  readonly conversationId?: string;
  readonly open: (signal: AbortSignal, receive: (chunk: Uint8Array) => void) => Promise<StreamEnd>;
  readonly notice: (event: SubscriptionNotice) => void;
  readonly interrupted: (reason: StreamEnd) => void;
}

export function watchSubscription(options: SubscriptionOptions): () => void {
  let timer: ReturnType<typeof setTimeout>;
  let active: AbortController | undefined;
  let stopped = false;
  let delay = 250;

  function stop() {
    stopped = true;
    clearTimeout(timer);
    active?.abort();
  }

  function connect() {
    if (stopped) return;
    const decoder = new SubscriptionDecoder(options.conversationId);
    const connection = active = new AbortController();
    const { signal } = connection;
    const started = Date.now();
    function end(reason: StreamEnd) {
      if (signal.aborted) return;
      clearTimeout(timer);
      connection.abort();
      if (reason === 'disconnected') {
        timer = setTimeout(connect, Math.min(15_000, delay * (0.8 + Math.random() * 0.4)));
        delay = Math.min(15_000, delay * 2);
      } else stop();
      options.interrupted(reason);
    }
    const timeout = () => end('disconnected');
    timer = setTimeout(timeout, 15_000);
    function receive(bytes: Uint8Array) {
      if (signal.aborted) return;
      try {
        for (const event of decoder.push(bytes)) {
          clearTimeout(timer);
          if (Date.now() - started >= 15_000) delay = 250;
          timer = setTimeout(timeout, 45_000);
          if (!event) continue;
          if (event.type === 'catalog') stop();
          options.notice(event);
          if (signal.aborted) return;
        }
      } catch {
        end('disconnected');
      }
    }
    void options.open(signal, receive).then(end, () => end('refused'));
  }

  connect();
  return stop;
}
