/**
 * Decision record (GUI rework P4 layer C, 2026-12-09):
 * - Extracted from PlatformIntegrationsSection to keep controller files concise
 *   (< 600 lines) while preserving all add/onboard/register state transitions:
 *   debounced existing-operation recovery (currentAdd), unknown-outcome latches
 *   for both onboard and register, App Secret never held in React state (the
 *   dialog hands register a take that reads and clears the uncontrolled field;
 *   nothing refills it), and pre-open capability refusal notifications.
 */
import { useEffect, useState, type MutableRefObject } from 'react';
import { ClientError, methodRefusal, type MethodRefusal } from '../../../client';
import {
  capabilityRefusal,
  type AdapterOperation,
  type AddPlatformInput,
  type PlatformIntegrationsApi,
  type PlatformProvider,
} from '../platform-integrations-api';
import { active } from '../platform-integrations-view';
import type { PlatformNoticeModel } from './platforms-view-model';

const VALID_NAME = /^[a-z0-9][a-z0-9._-]*$/;

export const ADD_BUTTON_LABEL = '添加平台接入';
const ADD_SUBMIT_LABEL = '开始添加';
const MISSING_APP_FIELDS = '使用已有应用需要 App ID 和 App Secret。';
const UNKNOWN_REGISTRATION_ERROR = '添加结果未知，请关闭后重新加载配置并查看列表。';

export interface UsePlatformsAddOptions {
  readonly api: PlatformIntegrationsApi;
  readonly generation: MutableRefObject<number>;
  readonly busy: string | null;
  readonly setBusy: (next: string | null) => void;
  readonly setNotice: (next: PlatformNoticeModel | null) => void;
  readonly setPendingReload: (next: boolean) => void;
  readonly reload: (current?: number) => Promise<{ readonly ok: boolean; readonly refusal: MethodRefusal | null }>;
  readonly notifyUnavailable: (subject: string, refusal: MethodRefusal) => void;
}

export interface PlatformsAddState {
  readonly addOpen: boolean;
  readonly addPlatform: PlatformProvider;
  readonly addMode: 'create' | 'adopt';
  readonly addName: string;
  readonly addAppId: string;
  readonly addOperation: AdapterOperation | null;
  readonly addError: string | null;
  readonly addReadPending: boolean;
  readonly addReadFailed: boolean;
  readonly registrationUnknown: boolean;
  readonly clearRegistrationUnknown: () => void;
  readonly openAdd: () => void;
  readonly closeAdd: () => void;
  readonly changeAddPlatform: (provider: PlatformProvider) => void;
  readonly changeAddMode: (mode: 'create' | 'adopt') => void;
  readonly changeAddName: (value: string) => void;
  readonly changeAddAppId: (value: string) => void;
  readonly retryAddRead: () => void;
  readonly beginAdd: () => Promise<void>;
  readonly register: (takeSecret: () => string) => Promise<void>;
  readonly pollAdd: () => Promise<void>;
  readonly cancelAdd: () => Promise<void>;
}

/** Manages add-platform dialog state (onboard creation and existing-app registration). */
export function usePlatformsAdd({
  api,
  generation,
  busy,
  setBusy,
  setNotice,
  setPendingReload,
  reload,
  notifyUnavailable,
}: UsePlatformsAddOptions): PlatformsAddState {
  const [addOpen, setAddOpen] = useState(false);
  const [addReadPending, setAddReadPending] = useState(false);
  const [addReadFailed, setAddReadFailed] = useState(false);
  const [addReadAttempt, setAddReadAttempt] = useState(0);
  const [addPlatform, setAddPlatform] = useState<PlatformProvider>('lark');
  const [addMode, setAddMode] = useState<'create' | 'adopt'>('create');
  const [addName, setAddName] = useState('');
  const [addAppId, setAddAppId] = useState('');
  const [addOperation, setAddOperation] = useState<AdapterOperation | null>(null);
  const [addError, setAddError] = useState<string | null>(null);
  const [registrationUnknown, setRegistrationUnknown] = useState(false);

  useEffect(() => {
    setAddOpen(false);
    setAddReadPending(false);
    setAddReadFailed(false);
    setAddOperation(null);
    setAddError(null);
    setRegistrationUnknown(false);
  }, [api]);

  async function finishAdd(operation: AdapterOperation, current: number): Promise<void> {
    setPendingReload(operation.reloaded === false);
    setAddOpen(false);
    await reload(current);
    if (current !== generation.current) return;
    setNotice(operation.reloaded === false
      ? { tone: 'warning', text: '接入已保存，请重新加载配置。' }
      : { tone: 'info', text: '平台接入已添加。' });
  }

  useEffect(() => {
    if (!api.currentAdd || !addOpen || addMode !== 'create' || !VALID_NAME.test(addName.trim())) {
      setAddReadPending(false);
      setAddReadFailed(false);
      return;
    }
    let cancelled = false;
    setAddReadPending(true);
    setAddReadFailed(false);
    setAddError(null);
    const current = generation.current;
    const timer = setTimeout(() => {
      void api.currentAdd!(addName.trim()).then((operation) => {
        if (cancelled) return;
        setAddOperation(operation);
        setAddReadPending(false);
        if (operation?.status === 'succeeded') void finishAdd(operation, current);
      }).catch((error: unknown) => {
        if (cancelled) return;
        setAddReadPending(false);
        if (methodRefusal(error)) return;
        setAddReadFailed(true);
        setAddError('添加记录读取失败，请重试。');
      });
    }, 200);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [api, addOpen, addMode, addName, addReadAttempt]);

  function clearAddOutcome(): void {
    setAddOperation(null);
    setAddReadFailed(false);
    if (!registrationUnknown) setAddError(null);
  }

  function openAdd(): void {
    const refusal = capabilityRefusal(api.capabilities?.add);
    if (refusal) {
      notifyUnavailable(ADD_BUTTON_LABEL, refusal);
      return;
    }
    setAddOpen(true);
    if (addOperation && active(addOperation)) return;
    setAddPlatform('lark');
    setAddMode(api.beginAdd && capabilityRefusal(api.capabilities?.onboard) === null ? 'create' : 'adopt');
    setAddName('');
    setAddAppId('');
    setAddOperation(null);
    setAddError(registrationUnknown ? UNKNOWN_REGISTRATION_ERROR : null);
  }

  function closeAdd(): void {
    if (busy?.startsWith('add')) return;
    setAddOpen(false);
    setAddError(null);
  }

  function validateName(): string | null {
    const name = addName.trim();
    if (!name) {
      setAddError('请输入接入名称。');
      return null;
    }
    if (!VALID_NAME.test(name)) {
      setAddError('名称须以小写字母或数字开头，仅含小写字母、数字、点、下划线或连字符。');
      return null;
    }
    return name;
  }

  async function beginAdd(): Promise<void> {
    if (!api.beginAdd || busy || addReadPending || addReadFailed || (addOperation && active(addOperation)) || registrationUnknown) {
      return;
    }
    const name = validateName();
    if (!name) return;
    const refusal = capabilityRefusal(api.capabilities?.onboard);
    if (refusal) {
      notifyUnavailable(ADD_SUBMIT_LABEL, refusal);
      return;
    }
    const input: AddPlatformInput = { provider: addPlatform, name, mode: 'create' };
    setBusy('add');
    setAddError(null);
    const current = generation.current;
    try {
      const operation = await api.beginAdd(input);
      if (generation.current !== current) return;
      setAddOperation(operation);
      if (operation.status === 'succeeded') {
        await finishAdd(operation, current);
      }
    } catch (error) {
      if (generation.current !== current) return;
      const refused = methodRefusal(error);
      if (refused) {
        notifyUnavailable(ADD_SUBMIT_LABEL, refused);
        return;
      }
      const rejected = error instanceof ClientError && (error.dispatch === 'not-dispatched'
        || ['ADAPTER_EXISTS', 'INVALID_ARGUMENT', 'CALLER_NOT_AUTHORIZED', 'DAEMON_NOT_READY', 'ADAPTER_ONBOARD_UNAVAILABLE'].includes(error.code));
      if (rejected) setAddError(`添加失败（${error.code}）。`);
      else {
        setAddOperation({ operationId: '', adapter: name, provider: addPlatform, kind: 'add', status: 'unknown' });
        setAddError('添加结果未确认，请刷新添加状态。');
      }
    } finally {
      if (generation.current === current) setBusy(null);
    }
  }

  async function register(takeSecret: () => string): Promise<void> {
    if (!api.register || busy || (addOperation && active(addOperation)) || registrationUnknown) {
      return;
    }
    const name = validateName();
    if (!name) return;
    if (!addAppId.trim()) {
      setAddError(MISSING_APP_FIELDS);
      return;
    }
    const refusal = capabilityRefusal(api.capabilities?.register);
    if (refusal) {
      notifyUnavailable(ADD_SUBMIT_LABEL, refusal);
      return;
    }
    const appId = addAppId.trim();
    const secret = takeSecret();
    if (!secret) {
      setAddError(MISSING_APP_FIELDS);
      return;
    }
    setBusy('add');
    setAddError(null);
    const current = generation.current;
    try {
      const result = await api.register({ provider: addPlatform, name, appId, secret });
      if (generation.current !== current) return;
      setPendingReload(!result.reloaded);
      setAddOpen(false);
      await reload(current);
      if (generation.current !== current) return;
      setNotice(result.reloaded
        ? { tone: 'info', text: '平台接入已添加。' }
        : { tone: 'warning', text: '接入已保存，请重新加载配置。' });
    } catch (error) {
      if (generation.current !== current) return;
      const refused = methodRefusal(error);
      if (refused) {
        notifyUnavailable(ADD_SUBMIT_LABEL, refused);
        return;
      }
      const rejected = error instanceof ClientError && (error.dispatch === 'not-dispatched'
        || ['ADAPTER_EXISTS', 'INVALID_ARGUMENT', 'CALLER_NOT_AUTHORIZED', 'DAEMON_NOT_READY'].includes(error.code));
      if (rejected) setAddError(error.code === 'ADAPTER_EXISTS' ? '同名平台接入已存在。' : `添加失败（${error.code}）。`);
      else {
        setRegistrationUnknown(true);
        setPendingReload(true);
        setAddError(UNKNOWN_REGISTRATION_ERROR);
      }
    } finally {
      if (generation.current === current) setBusy(null);
    }
  }

  async function pollAdd(): Promise<void> {
    if (!api.addOperation || !addOperation || busy) return;
    const current = generation.current;
    setBusy('add-poll');
    try {
      const next = addOperation.operationId
        ? await api.addOperation(addOperation.operationId)
        : await api.currentAdd?.(addOperation.adapter);
      if (current !== generation.current) return;
      setAddError(next === null ? '未找到这次添加的记录。请重新开始添加。' : null);
      if (next !== undefined) setAddOperation(next);
      if (next?.status === 'succeeded') await finishAdd(next, current);
    } catch (error) {
      if (current !== generation.current) return;
      const refusal = methodRefusal(error);
      if (refusal) notifyUnavailable('刷新添加状态', refusal);
      else setAddError('添加记录读取失败。');
    } finally {
      if (current === generation.current) setBusy(null);
    }
  }

  async function cancelAdd(): Promise<void> {
    if (!api.cancelAdd || !addOperation?.operationId || busy) return;
    const current = generation.current;
    setBusy('add-cancel');
    try {
      const next = await api.cancelAdd(addOperation.operationId);
      if (current !== generation.current) return;
      setAddOperation(next);
      setAddError(null);
    } catch (error) {
      if (current !== generation.current) return;
      const refusal = methodRefusal(error);
      if (refusal) notifyUnavailable('取消添加', refusal);
      else setAddError('取消结果尚未确认。');
    } finally {
      if (current === generation.current) setBusy(null);
    }
  }

  return {
    addOpen,
    addPlatform,
    addMode,
    addName,
    addAppId,
    addOperation,
    addError,
    addReadPending,
    addReadFailed,
    registrationUnknown,
    clearRegistrationUnknown: () => setRegistrationUnknown(false),
    openAdd,
    closeAdd,
    changeAddPlatform: (provider) => {
      setAddPlatform(provider);
      clearAddOutcome();
    },
    changeAddMode: (mode) => {
      setAddMode(mode);
      if (mode === 'create') setAddReadPending(Boolean(api.currentAdd && addName.trim()));
      clearAddOutcome();
    },
    changeAddName: (value) => {
      setAddName(value);
      setAddReadPending(Boolean(api.currentAdd && value.trim()));
      clearAddOutcome();
    },
    changeAddAppId: (value) => {
      setAddAppId(value);
      clearAddOutcome();
    },
    retryAddRead: () => setAddReadAttempt((value) => value + 1),
    beginAdd,
    register,
    pollAdd,
    cancelAdd,
  };
}
