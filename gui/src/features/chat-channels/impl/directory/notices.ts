/**
 * Decision record (#1892, 2026-12-24; design group-list-notice-2026-12-23 §5):
 * - A groups notice, or a stream that asked for them opening again, makes the conversation directory read once.
 *   Notices within 50 ms share the read, and any number of them during a read cause exactly one more after it,
 *   because that read may predate the change.
 * - Every directory read counts, whoever started it: one that begins after a notice answers it, and a notice never
 *   starts a read beside one under way, which would discard the answer its caller is waiting for.
 * - A read answers only when its result could still be used. A page that closes or moves on during its own lookup
 *   drops that result, so the notice stays open and the list is read again for whoever still shows it.
 * - A failed read is not repeated here. The list stays as it was, and the next notice or opening reads again.
 */
const COALESCE_MS = 50;

export class DirectoryNotices {
  private noticed = 0;
  private answered = 0;
  private reads = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor(private readonly reread: () => void) {}

  changed(): void {
    this.noticed += 1;
    this.schedule();
  }

  async read<T>(run: () => Promise<T>, usable: () => boolean): Promise<T> {
    const covers = this.noticed;
    this.reads += 1;
    clearTimeout(this.timer);
    try {
      return await run();
    } finally {
      this.reads -= 1;
      if (usable()) this.answered = Math.max(this.answered, covers);
      this.schedule();
    }
  }

  stop(): void {
    this.answered = this.noticed;
    clearTimeout(this.timer);
  }

  private schedule(): void {
    clearTimeout(this.timer);
    if (this.noticed > this.answered && this.reads === 0) this.timer = setTimeout(this.reread, COALESCE_MS);
  }
}
