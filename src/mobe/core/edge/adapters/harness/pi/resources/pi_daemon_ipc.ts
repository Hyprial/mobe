/**
 * Daemon IPC for mobe's Pi terminal tools.
 *
 * Decision record (W1E-1, 2026-11-21):
 * - sessionRefFromFile drops the POSIX-only group/other mode-bit mask check per
 *   Owner Shell-3 ruling (relying on the private Home/state root boundary while
 *   keeping non-symlink, regular-file, size, and POSIX euid checks) so Windows
 *   synthesized file modes do not reject valid interactive session-ref files.
 * - daemonSocketPath resolves the default home directory fallback via Node's
 *   `os.homedir()` instead of an ambient POSIX home environment variable.
 *
 * Each tool answers with one request against the owning daemon's
 * version-1 newline-delimited JSON IPC (the exact wire
 * `mobe.mcp.unix.UnixDaemonConnection` speaks), signed with the session's own
 * canonical actor + session ref, read from the injected environment:
 *
 *   MOBE_WORKER_ACTOR        the session's canonical agent URI
 *   MOBE_WORKER_SESSION_REF  the session ref the daemon's fence accepts
 *   MOBE_WORKER_SESSION_REF_FILE  secure interactive binding file when the
 *                           ref cannot be published before the TUI starts
 *   MOBE_HOME / HARNESS_STATE_DIR  locate THIS daemon's socket, never an
 *                           ambient production daemon
 */

import { randomUUID } from "node:crypto";
import { closeSync, constants, fstatSync, lstatSync, openSync, readFileSync } from "node:fs";
import { homedir } from "node:os";

import { connectLocalIpc } from "./pi_local_ipc.ts";

export const IPC_VERSION = 1;
export const IPC_TIMEOUT_MS = 15_000;
export const IPC_MAX_BYTES = 8 * 1024 * 1024;

export interface WorkerIdentity {
  actor: string;
  sessionRef: string;
}

export type DaemonResult = Record<string, unknown>;

export class DaemonIpcError extends Error {
  readonly code: string;
  readonly data: unknown;

  constructor(code: string, message: string, data?: unknown) {
    super(`${code}: ${message}`);
    this.name = "DaemonIpcError";
    this.code = code;
    this.data = data;
  }
}

export class DaemonTransportError extends Error {}

const DAEMON_UNAVAILABLE = "DAEMON_UNAVAILABLE: Harness daemon is not reachable";

function sessionRefFromFile(path: string): string | null {
  let descriptor: number | null = null;
  try {
    if (lstatSync(path).isSymbolicLink()) return null;
    descriptor = openSync(path, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0));
    const metadata = fstatSync(descriptor);
    const effectiveUid = process.geteuid?.();
    if (
      !metadata.isFile() ||
      metadata.size > 4096 ||
      (effectiveUid !== undefined && metadata.uid !== effectiveUid)
    ) return null;
    const value = readFileSync(descriptor, "utf8").trim();
    return value && !/\s/.test(value) ? value : null;
  } catch {
    return null;
  } finally {
    if (descriptor !== null) closeSync(descriptor);
  }
}

export function identityFromEnv(): WorkerIdentity | null {
  const actor = process.env.MOBE_WORKER_ACTOR?.trim();
  const directRef = process.env.MOBE_WORKER_SESSION_REF?.trim();
  const refFile = process.env.MOBE_WORKER_SESSION_REF_FILE?.trim();
  if (directRef && refFile) return null;
  const sessionRef = directRef || (refFile ? sessionRefFromFile(refFile) : null);
  if (!actor || !sessionRef) return null;
  return { actor, sessionRef };
}

export function daemonSocketPath(): string {
  const stateDir = process.env.HARNESS_STATE_DIR?.trim();
  const mobeHome = process.env.MOBE_HOME?.trim();
  if (stateDir) return `${stateDir}/daemon.sock`;
  if (mobeHome) return `${mobeHome}/state/daemon.sock`;
  const explicit = process.env.HARNESS_SOCKET_PATH?.trim();
  if (explicit) return explicit;
  return `${homedir()}/.mobe/state/daemon.sock`;
}

export function callDaemon(
  method: string,
  params: Record<string, unknown>,
  mutation: boolean,
): Promise<DaemonResult> {
  return new Promise((resolve, reject) => {
    const frame = {
      version: IPC_VERSION,
      id: mutation ? randomUUID() : null,
      method,
      params,
    };
    let socket: ReturnType<typeof connectLocalIpc>;
    try {
      const endpoint = daemonSocketPath();
      socket = connectLocalIpc(endpoint);
    } catch (error) {
      const message = error instanceof Error && "code" in error
        ? DAEMON_UNAVAILABLE
        : "IPC_INVALID_ENDPOINT: invalid local daemon IPC endpoint";
      reject(new DaemonTransportError(message));
      return;
    }
    let buffer = Buffer.alloc(0);
    let settled = false;
    const timer = setTimeout(() => {
      finish(() =>
        reject(
          new DaemonTransportError("IPC_TIMEOUT: timed out waiting for the daemon"),
        ),
      );
    }, IPC_TIMEOUT_MS);
    const finish = (action: () => void) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      socket.destroy();
      action();
    };
    socket.on("connect", () => {
      socket.write(JSON.stringify(frame) + "\n");
    });
    socket.on("data", (chunk: Buffer) => {
      buffer = Buffer.concat([buffer, chunk]);
      if (buffer.length > IPC_MAX_BYTES) {
        finish(() =>
          reject(
            new DaemonTransportError("IPC_RESPONSE_TOO_LARGE: daemon IPC response exceeded 8 MiB"),
          ),
        );
        return;
      }
      const newline = buffer.indexOf(0x0a);
      if (newline < 0) return;
      const line = buffer.subarray(0, newline).toString("utf-8");
      let document: Record<string, unknown>;
      try {
        document = JSON.parse(line);
      } catch {
        finish(() => reject(new DaemonTransportError("daemon returned invalid JSON")));
        return;
      }
      if (!document || document.version !== IPC_VERSION) {
        finish(() => reject(new DaemonTransportError("daemon returned an invalid IPC envelope")));
        return;
      }
      const failure = document.error;
      if (failure && typeof failure === "object") {
        const envelope = failure as Record<string, unknown>;
        const code = String(envelope.code ?? "DAEMON_ERROR");
        const message = String(envelope.message ?? "daemon request failed");
        finish(() => reject(new DaemonIpcError(code, message, envelope.data)));
        return;
      }
      const result = document.result;
      if (!result || typeof result !== "object" || Array.isArray(result)) {
        finish(() => reject(new DaemonTransportError("daemon result must be an object")));
        return;
      }
      finish(() => resolve(result as DaemonResult));
    });
    socket.on("error", () => {
      finish(() => reject(new DaemonTransportError(DAEMON_UNAVAILABLE)));
    });
    socket.on("end", () => {
      finish(() =>
        reject(new DaemonTransportError("DAEMON_DISCONNECTED: daemon closed IPC before responding")),
      );
    });
  });
}
