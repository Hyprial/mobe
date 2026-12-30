/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.8):
 * - The per-block runner is memoised: the read callbacks and the mount effect depend on it, so a fresh object per
 *   render would re-read on every render without end.
 * - A block whose port is gone after the ports change is cleared, not left showing the old answer
 *   (critic-509 n2, 2026-12-09).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ClientError } from '../../../../client';
import type { DeviceApis } from '../api/device-apis';
import type { DaemonState } from '../device-page/device-page-view-model';
import { daemonFailure } from '../device-page/use-device-page-controller';
import {
  toDiagnosticsViewModel,
  type DiagnosticsActions,
  type DiagnosticsViewModel,
  type LogsState,
  type SnapshotState,
} from './diagnostics-view-model';

function useLatest() {
  const generation = useRef(0);
  const pending = useRef<AbortController | null>(null);
  const begin = useCallback(() => {
    const current = ++generation.current;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    return { signal: controller.signal, live: () => current === generation.current && !controller.signal.aborted };
  }, []);
  const stop = useCallback(() => {
    ++generation.current;
    pending.current?.abort();
  }, []);
  return useMemo(() => ({ begin, stop }), [begin, stop]);
}

function unknownDispatch(error: unknown): boolean {
  return error instanceof ClientError && error.dispatch === 'unknown';
}

export function useDiagnosticsController(
  apis: DeviceApis,
): { readonly model: DiagnosticsViewModel; readonly actions: DiagnosticsActions } {
  const [service, setService] = useState<DaemonState | null>(apis.status ? { kind: 'loading' } : null);
  const [snapshot, setSnapshot] = useState<SnapshotState | null>(apis.diagnostic ? { kind: 'loading' } : null);
  const [logs, setLogs] = useState<LogsState | null>(apis.logs ? { kind: 'loading' } : null);
  const serviceRun = useLatest();
  const snapshotRun = useLatest();
  const logsRun = useLatest();

  const readService = useCallback(async () => {
    if (!apis.status) {
      setService(null);
      return;
    }
    const run = serviceRun.begin();
    setService({ kind: 'loading' });
    try {
      const status = await apis.status(run.signal);
      if (run.live()) setService({ kind: 'ready', status });
    } catch (error) {
      if (run.live()) setService(daemonFailure(error));
    }
  }, [apis, serviceRun]);

  const readSnapshot = useCallback(async () => {
    if (!apis.diagnostic) {
      setSnapshot(null);
      return;
    }
    const run = snapshotRun.begin();
    setSnapshot({ kind: 'loading' });
    try {
      const value = await apis.diagnostic(run.signal);
      if (run.live()) setSnapshot({ kind: 'ready', snapshot: value });
    } catch (error) {
      if (run.live()) setSnapshot({ kind: unknownDispatch(error) ? 'unknown' : 'failed' });
    }
  }, [apis, snapshotRun]);

  const readLogs = useCallback(async (cursors: readonly (string | undefined)[] = [undefined]) => {
    if (!apis.logs) {
      setLogs(null);
      return;
    }
    const run = logsRun.begin();
    setLogs({ kind: 'loading' });
    try {
      const page = await apis.logs(cursors.at(-1), run.signal);
      if (run.live()) setLogs({ kind: 'ready', page, cursors });
    } catch (error) {
      if (!run.live()) return;
      if (error instanceof ClientError && error.code === 'LOG_CURSOR_INVALID') setLogs({ kind: 'expired' });
      else setLogs({ kind: unknownDispatch(error) ? 'unknown' : 'failed' });
    }
  }, [apis, logsRun]);

  useEffect(() => {
    void readService();
    void readSnapshot();
    void readLogs();
    return () => {
      serviceRun.stop();
      snapshotRun.stop();
      logsRun.stop();
    };
  }, [readService, readSnapshot, readLogs, serviceRun, snapshotRun, logsRun]);

  const ready = logs?.kind === 'ready' ? logs : null;
  return {
    model: toDiagnosticsViewModel(snapshot, logs, service),
    actions: {
      onRefreshService: () => void readService(),
      onRefreshSnapshot: () => void readSnapshot(),
      onRefreshLogs: () => void readLogs(),
      onPreviousPage: () => {
        if (ready && ready.cursors.length > 1) void readLogs(ready.cursors.slice(0, -1));
      },
      onNextPage: () => {
        if (ready?.page.nextCursor) void readLogs([...ready.cursors, ready.page.nextCursor]);
      },
    },
  };
}
