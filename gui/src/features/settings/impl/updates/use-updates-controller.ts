/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.8):
 * - Each block reads on mount and on its own 刷新, keeping the latest-answer rule of useUpgradeStatus.
 * - autoupdate.status not-ready codes (HTTP_NOT_READY, DAEMON_NOT_READY, DAEMON_RESTORING) are not-ready, an unknown
 *   dispatch is unknown, anything else failed; the step and history reads distinguish only unknown and failed.
 * - A block whose port is gone after the ports change is cleared, not left showing the old answer
 *   (critic-509 n2, 2026-12-09).
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { ClientError } from '../../../../client';
import type { DeviceApis, UpdateChange } from '../api/device-apis';
import { toUpdatesViewModel, type CheckState, type Loaded, type UpdatesActions, type UpdatesViewModel, type WriteState } from './updates-view-model';

const NOT_READY = new Set(['HTTP_NOT_READY', 'DAEMON_NOT_READY', 'DAEMON_RESTORING']);

function failureKind(error: unknown, notReady: boolean): 'failed' | 'unknown' | 'not-ready' {
  if (!(error instanceof ClientError)) return 'failed';
  if (notReady && NOT_READY.has(error.code)) return 'not-ready';
  return error.dispatch === 'unknown' ? 'unknown' : 'failed';
}

function useBlock<T>(read: ((signal?: AbortSignal) => Promise<T>) | undefined, notReady: boolean) {
  const [state, setState] = useState<Loaded<T> | null>(read ? { kind: 'loading' } : null);
  const generation = useRef(0);
  const pending = useRef<AbortController | null>(null);
  const refresh = useCallback(async (preserve = false) => {
    if (!read) {
      setState(null);
      return;
    }
    const current = ++generation.current;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    if (!preserve) setState({ kind: 'loading' });
    try {
      const value = await read(controller.signal);
      if (current === generation.current && !controller.signal.aborted) {
        setState({ kind: 'ready', value });
        return value;
      }
    } catch (error) {
      if (!preserve && current === generation.current && !controller.signal.aborted) {
        setState({ kind: failureKind(error, notReady) });
      }
    }
  }, [read, notReady]);
  useEffect(() => {
    void refresh();
    return () => {
      ++generation.current;
      pending.current?.abort();
    };
  }, [refresh]);
  return { state, refresh };
}

function matches(change: UpdateChange, value: { track: string | null; autoUpgradeEnabled: boolean | null }) {
  return 'enabled' in change ? value.autoUpgradeEnabled === change.enabled : value.track === change.track;
}

function useCheck(apis: DeviceApis, track: string | null, running?: string) {
  const [state, setState] = useState<CheckState>({ kind: 'idle' });
  const pending = useRef<AbortController | null>(null);
  const reset = useCallback(() => {
    pending.current?.abort();
    pending.current = null;
    setState({ kind: 'idle' });
  }, []);
  useEffect(() => {
    reset();
    return () => pending.current?.abort();
  }, [apis.checkUpdate, apis.autoupdate, apis.status, track, running, reset]);

  async function check() {
    if (!apis.checkUpdate || !track || !running || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setState({ kind: 'checking' });
    try {
      const result = await apis.checkUpdate(controller.signal);
      if (controller.signal.aborted) return;
      if (result.track !== track) {
        setState({ kind: 'failed' });
      } else if (result.currentVersion !== running) {
        setState({ kind: 'reopen' });
      } else if (result.availableDecision === 'upgrade') {
        setState({ kind: 'upgrade', version: result.availableVersion });
      } else {
        setState({ kind: result.availableDecision });
      }
    } catch {
      if (!controller.signal.aborted) setState({ kind: 'failed' });
    } finally {
      if (pending.current === controller) pending.current = null;
    }
  }

  return { state, reset, check: apis.checkUpdate && track && running ? check : undefined };
}

export function useUpdatesController(
  apis: DeviceApis,
): { readonly model: UpdatesViewModel; readonly actions: UpdatesActions } {
  const autoupdate = useBlock(apis.autoupdate, true);
  const daemon = useBlock(apis.status, true);
  const version = daemon.state?.kind === 'ready' ? daemon.state.value.version : undefined;
  const track = autoupdate.state?.kind === 'ready' && autoupdate.state.value.installKind === 'script'
    ? autoupdate.state.value.track : null;
  const probe = useCheck(apis, track, version);
  const steps = useBlock(apis.steps, false);
  const history = useBlock(apis.history, false);
  const [write, setWrite] = useState<WriteState>('idle');
  const active = useRef<UpdateChange | null>(null);
  const configureUpdate = apis.autoupdate ? apis.configureUpdate : undefined;
  useEffect(() => {
    setWrite('idle');
    return () => { active.current = null; };
  }, [apis.autoupdate, configureUpdate]);

  async function configure(change: UpdateChange) {
    if (!configureUpdate || active.current || write === 'unknown') return;
    probe.reset();
    active.current = change;
    setWrite('saving');
    try {
      const receipt = await configureUpdate(change);
      if (active.current !== change) return;
      const current = await autoupdate.refresh(true);
      if (active.current !== change) return;
      setWrite(current && matches(change, receipt) && matches(change, current) ? 'idle' : 'unknown');
    } catch (error) {
      if (active.current !== change) return;
      const unknown = !(error instanceof ClientError) || error.dispatch === 'unknown' || error.code === 'SUBMIT_OUTCOME_UNKNOWN';
      const recovery = 'track' in change && error instanceof ClientError
        && error.dispatch === 'dispatched' && error.code === 'SERVICE_UNAVAILABLE';
      setWrite(unknown ? 'unknown' : recovery ? 'recovery' : 'failed');
    } finally {
      if (active.current === change) active.current = null;
    }
  }

  return {
    model: toUpdatesViewModel({
      autoupdate: autoupdate.state, steps: steps.state, history: history.state,
      write: configureUpdate ? write : undefined,
      version, versionUnavailable: Boolean(daemon.state && daemon.state.kind !== 'loading' && !version),
      check: probe.check ? probe.state : undefined,
    }),
    actions: {
      onCheck: probe.check,
      onConfigure: configureUpdate ? configure : undefined,
      onRefreshAutoupdate: () => {
        if (active.current) return;
        probe.reset();
        setWrite('idle');
        void autoupdate.refresh();
        void daemon.refresh();
      },
      onRefreshSteps: () => void steps.refresh(),
      onRefreshHistory: () => void history.refresh(),
    },
  };
}
