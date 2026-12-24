/**
 * Decision record (#1892, 2026-12-24; design group-list-notice-2026-12-23 §5):
 * - A groups notice, or a stream that asked for them opening again, makes the conversation directory read once.
 *   Notices within 50 ms share the read, and any number of them during a read cause exactly one more after it,
 *   because that read may predate the change.
 * - Every directory read counts, whoever started it: one that begins after a notice answers it, and a notice never
 *   starts a read beside one under way, which would discard the answer its caller is waiting for.
 * - A failed read is not repeated here. The list stays as it was, and the next notice or opening reads again.
 */
const COALESCE_MS = 50;

export class DirectoryNotices {
  private owed = false;
  private reads = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor(private readonly reread: () => void) {}

  changed(): void {
    this.owed = true;
    this.schedule();
  }

  async read<T>(run: () => Promise<T>): Promise<T> {
    this.owed = false;
    this.reads += 1;
    try {
      return await run();
    } finally {
      this.reads -= 1;
      this.schedule();
    }
  }

  stop(): void {
    this.owed = false;
    clearTimeout(this.timer);
  }

  private schedule(): void {
    clearTimeout(this.timer);
    if (this.owed && this.reads === 0) this.timer = setTimeout(this.reread, COALESCE_MS);
  }
}
