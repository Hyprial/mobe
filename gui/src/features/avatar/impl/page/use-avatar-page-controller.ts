/**
 * Decision record (GUI rework P2 layer 7, 2026-12-09; P2-plan §1.9, §2.3, §2.5):
 * - Until the user changes something the page follows the draft or the loader, so a late `avatar.list` answer still
 *   shows; the first change freezes the choice, which then survives a revision conflict.
 * - 完成 without a change goes back and sends nothing. A draft subject writes `{look, imageId}` to the draft store and
 *   goes back. A saved subject calls `avatar.set` with the loader's revision, sending `imageId` only when it changed
 *   (`null` removes the image); success clears that subject's draft, toasts 「头像已更新」 and goes back.
 *   `AVATAR_REVISION_CONFLICT` (the loader rereads the key) warns 「头像刚被改过，已刷新」 and keeps the choice for another
 *   完成. Other failures show `avatarFailureMessage` and stay on the page.
 * - A file that is not a JPG / PNG up to 5 MB is refused before any request with the shared rule text. The upload shows
 *   its progress and can be cancelled; a cancelled upload says so, a failed one keeps its outcome line (unknown or
 *   failed) and notifies with the reason. The image just uploaded previews from the local file's `blob:` URL, released
 *   when replaced or when the page goes away. Only a confirmed save receives a success badge.
 * Decision record (DEV-UI-05, 2026-12-12):
 * - With connected ports and a valid target, shape and colour stay operable for local preview even when `avatar.set`
 *   or `avatar.image.upload.*` is refused by the catalog; absent ports or invalid/unowned targets stay preview-only.
 * - Clicking upload without an upload port, or 完成 without a set port, reports via `notifyUnavailable` (or
 *   `unavailableNotice`) without opening a file chooser, writing drafts, inventing records, or faking save.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { MobeHue, MobeLook, MobeShape } from '../../../../components/avatar';
import { unavailableNotice, type NotifyInput, type UnavailableDetail } from '../../../../components/notifications';
import { DomainError, methodRefusal } from '../../../../client';
import type { AvatarPageSubject } from '../../../../state/routes';
import { avatarFailureMessage } from '../data/avatar-errors';
import { daemonSubjectOf } from '../data/avatar-keys';
import { AVATAR_IMAGE_RULE, AvatarImageRejected, acceptsAvatarImage } from '../data/image-bytes';
import type { AvatarPorts } from '../data/ports';
import { useAvatar, useAvatarImage } from '../data/use-avatar';
import {
  avatarPageTargetOf,
  buildAvatarPageViewModel,
  defaultLookOf,
  type AvatarChoice,
  type AvatarPageActions,
  type AvatarPageViewModel,
  type AvatarUploadState,
} from './avatar-page-view-model';

export interface AvatarDraftAccess {
  readonly get: (key: string) => { readonly look: MobeLook | null; readonly imageId: string | null } | undefined;
  readonly set: (key: string, draft: { readonly look: MobeLook | null; readonly imageId: string | null }) => void;
  readonly clear: (key: string) => void;
}

export interface AvatarPageControllerInput {
  readonly subject: AvatarPageSubject;
  readonly owner: string | null;
  readonly ports: AvatarPorts | undefined;
  readonly drafts: AvatarDraftAccess;
  readonly notify: (input: NotifyInput) => void;
  readonly notifyUnavailable?: (subject: string, detail?: UnavailableDetail) => void;
  readonly onBack: () => void;
}

export interface AvatarPageController {
  readonly model: AvatarPageViewModel;
  readonly actions: AvatarPageActions;
}

export const AVATAR_SAVED_TEXT = '头像已更新';
export const AVATAR_REFRESHED_TEXT = '头像刚被改过，已刷新';
export const UPLOAD_CANCELLED_TEXT = '已取消上传';

const NO_KEY = 'org:avatar-page' as const;

function objectUrlOf(file: File): string | null {
  return typeof URL.createObjectURL === 'function' ? URL.createObjectURL(file) : null;
}

function revoke(url: string | null): void {
  if (url && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url);
}

function revisionConflict(error: unknown): boolean {
  return error instanceof DomainError && error.code === 'AVATAR_REVISION_CONFLICT' && error.dispatch !== 'unknown';
}

/** The avatar page's controller: one subject, its draft or loaded avatar, and the save path. */
export function useAvatarPageController(input: AvatarPageControllerInput): AvatarPageController {
  const { subject, owner, ports } = input;
  const target = avatarPageTargetOf(subject, owner);
  const saved = target.kind === 'saved' ? target : null;
  const resolved = useAvatar(saved ? ports : undefined, saved ? saved.key : NO_KEY);
  const [draft] = useState(() => (target.kind === 'none' ? undefined : input.drafts.get(target.draftKey)));
  const [edit, setEdit] = useState<AvatarChoice | null>(null);
  const [upload, setUpload] = useState<AvatarUploadState | null>(null);
  const [uploaded, setUploaded] = useState<{ readonly imageId: string; readonly url: string | null } | null>(null);
  const [saving, setSaving] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const active = useRef(false);
  const finishing = useRef(false);
  const inputRef = useRef(input);
  inputRef.current = input;
  const uploadedUrl = useRef<string | null>(null);

  const fallback = defaultLookOf(target, subject);
  const base: AvatarChoice = draft
    ? { look: draft.look ?? fallback, imageId: draft.imageId }
    : saved
      ? { look: resolved.look ?? fallback, imageId: resolved.imageId }
      : { look: fallback, imageId: null };
  const choice = edit ?? base;
  const baseRef = useRef(base);
  baseRef.current = base;

  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
      abortRef.current?.abort();
      abortRef.current = null;
      revoke(uploadedUrl.current);
    };
  }, []);

  const editable = ports !== undefined && target.kind !== 'none' && (!saved || daemonSubjectOf(saved.key) !== null);
  const set = ports?.set;
  const send = ports?.upload;
  const setRefusal = ports?.refusals?.set;
  const uploadRefusal = ports?.refusals?.upload;

  const reportUnavailable = useCallback((label: string, detail?: UnavailableDetail) => {
    const current = inputRef.current;
    if (current.notifyUnavailable) current.notifyUnavailable(label, detail);
    else current.notify(unavailableNotice(label, detail));
  }, []);

  const change = useCallback((next: Partial<AvatarChoice>) => {
    setEdit((prev) => ({ ...(prev ?? baseRef.current), ...next }));
  }, []);

  const onUpload = useCallback(async (file: File) => {
    if (!send || !active.current || finishing.current) return;
    if (!acceptsAvatarImage(file)) {
      inputRef.current.notify({ tone: 'warning', text: AVATAR_IMAGE_RULE });
      return;
    }
    abortRef.current?.abort();
    const abort = new AbortController();
    abortRef.current = abort;
    setUpload({ sentBytes: 0, totalBytes: file.size, state: 'running' });
    try {
      const { imageId } = await send(file, abort.signal, (sentBytes, totalBytes) => {
        if (!abort.signal.aborted) setUpload({ sentBytes, totalBytes, state: 'running' });
      });
      abort.signal.throwIfAborted();
      if (abortRef.current !== abort) return;
      const url = objectUrlOf(file);
      revoke(uploadedUrl.current);
      uploadedUrl.current = url;
      setUploaded({ imageId, url });
      change({ imageId });
      setUpload(null);
    } catch (error) {
      if (abortRef.current !== abort) return;
      if (abort.signal.aborted) {
        setUpload(null);
        inputRef.current.notify({ tone: 'info', text: UPLOAD_CANCELLED_TEXT });
        return;
      }
      if (error instanceof AvatarImageRejected) {
        setUpload(null);
        inputRef.current.notify({ tone: 'warning', text: AVATAR_IMAGE_RULE });
        return;
      }
      const refusal = methodRefusal(error);
      if (refusal) {
        setUpload(null);
        reportUnavailable('上传图片', refusal);
        return;
      }
      const message = avatarFailureMessage(error);
      setUpload({ sentBytes: 0, totalBytes: file.size, state: message.dispatch === 'unknown' ? 'unknown' : 'failed' });
      inputRef.current.notify({ tone: message.dispatch === 'unknown' ? 'warning' : 'error', text: message.text });
    } finally {
      if (abortRef.current === abort) abortRef.current = null;
    }
  }, [send, change, reportUnavailable]);

  const onDone = useCallback(async () => {
    if (!active.current || finishing.current || abortRef.current !== null) return;
    if (!set) {
      reportUnavailable('保存头像', setRefusal ?? { source: 'avatar.set' });
      return;
    }
    const { drafts, notify, onBack } = inputRef.current;
    if (edit === null) {
      finishing.current = true;
      onBack();
      return;
    }
    if (target.kind === 'draft') {
      finishing.current = true;
      drafts.set(target.draftKey, { look: edit.look, imageId: edit.imageId });
      onBack();
      return;
    }
    if (!saved) return;
    finishing.current = true;
    setSaving(true);
    try {
      await set(saved.key, {
        look: edit.look,
        ...(edit.imageId !== resolved.imageId ? { imageId: edit.imageId } : {}),
        expectedRevision: resolved.revision,
      });
      if (!active.current) return;
      drafts.clear(saved.draftKey);
      setSaving(false);
      notify({ tone: 'success', text: AVATAR_SAVED_TEXT });
      onBack();
    } catch (error) {
      if (!active.current) return;
      finishing.current = false;
      setSaving(false);
      const refusal = methodRefusal(error);
      if (refusal) {
        reportUnavailable('保存头像', refusal);
      } else if (revisionConflict(error)) {
        notify({ tone: 'warning', text: AVATAR_REFRESHED_TEXT });
      } else {
        const failure = avatarFailureMessage(error);
        notify({ tone: failure.dispatch === 'unknown' ? 'warning' : 'error', text: failure.text });
      }
    }
  }, [edit, target.kind, target, saved, set, setRefusal, resolved.imageId, resolved.revision, reportUnavailable]);

  const draftImageId = choice.imageId === uploaded?.imageId || choice.imageId === resolved.imageId ? null : choice.imageId;
  const draftImage = useAvatarImage(ports, draftImageId);
  const imageUrl = choice.imageId === uploaded?.imageId ? uploaded.url
    : choice.imageId === resolved.imageId ? resolved.image : draftImage;

  const busy = saving || upload?.state === 'running';
  const actions: AvatarPageActions = {
    onBack: () => inputRef.current.onBack(),
    ...(editable ? {
      onShape: (shape: MobeShape) => change({ look: { ...choice.look, shape } }),
      onHue: (hue: MobeHue) => change({ look: { ...choice.look, hue } }),
      onDone: () => { if (!busy) void onDone(); },
      ...(choice.imageId !== null ? { onRemoveImage: () => { if (!busy) change({ imageId: null }); } } : {}),
      ...(send
        ? { onUpload: (file: File) => { if (!busy) void onUpload(file); } }
        : {
            onUploadRefused: () => {
              if (!busy) reportUnavailable('上传图片', uploadRefusal ?? { source: 'avatar.image.upload.begin' });
            },
          }),
      ...(upload?.state === 'running' ? { onCancelUpload: () => abortRef.current?.abort() } : {}),
    } : {}),
  };

  return {
    model: buildAvatarPageViewModel({ subject, choice, imageUrl, upload, saving, busy }),
    actions,
  };
}
