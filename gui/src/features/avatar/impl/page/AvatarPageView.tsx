/**
 * Decision record (GUI rework P2 layer 7, 2026-12-09; P2-plan §1.9, F §9.1, §9.8):
 * - The page root is `ShellPage` titled 「头像」 with the subject's own back target and wording; the page draws no back
 *   control of its own.
 * - Every control renders only with its action: without connected ports or a valid target the page shows the preview
 *   and the 「当前：…」 line and nothing else. When upload is declined (`onUploadRefused`), the upload button reports
 *   refusal without rendering a file input. While a save or an upload runs the controls stay in place, disabled; the
 *   upload line shows the bytes sent and 取消上传.
 * - Shape and colour are toggle buttons (`aria-pressed`) from the F mobé lists; the file input takes JPG / PNG.
 */
import { useRef } from 'react';
import { Avatar, MOBE_HUES, MOBE_SHAPES } from '../../../../components/avatar';
import { Button, ProgressBar } from '../../../../components/primitives';
import { ShellPage } from '../../../../components/shell';
import {
  AVATAR_IMAGE_NOTE,
  MOBE_NOTE,
  type AvatarPageActions,
  type AvatarPageViewModel,
} from './avatar-page-view-model';
import './avatar-page.css';

export interface AvatarPageViewProps {
  readonly model: AvatarPageViewModel;
  readonly actions: AvatarPageActions;
}

export function AvatarPageView({ model, actions }: AvatarPageViewProps) {
  const fileRef = useRef<HTMLInputElement>(null);
  const { onUpload, onUploadRefused } = actions;
  const imageSection = onUpload !== undefined || onUploadRefused !== undefined || actions.onRemoveImage !== undefined;
  return (
    <ShellPage title={model.title} onBack={actions.onBack} backLabel={model.backLabel}>
      <div className="avatar-page">
        <div className="avatar-page__preview">
          <Avatar subject={model.preview} size={52} decorative />
          <p className="avatar-page__current">{model.current}</p>
        </div>
        {imageSection ? (
          <section className="avatar-page__section" aria-label="图片">
            <h2 className="avatar-page__heading">图片</h2>
            <p className="avatar-page__note">{AVATAR_IMAGE_NOTE}</p>
            <div className="avatar-page__row">
              {onUpload ? (
                <>
                  <input
                    ref={fileRef}
                    className="avatar-page__file"
                    type="file"
                    accept="image/jpeg,image/png"
                    aria-label={model.uploadLabel}
                    onChange={(event) => {
                      const file = event.target.files?.[0];
                      event.target.value = '';
                      if (file) onUpload(file);
                    }}
                  />
                  <Button variant="secondary" size="sm" disabled={model.busy} onClick={() => fileRef.current?.click()}>
                    {model.uploadLabel}
                  </Button>
                </>
              ) : onUploadRefused ? (
                <Button variant="secondary" size="sm" disabled={model.busy} onClick={onUploadRefused}>
                  {model.uploadLabel}
                </Button>
              ) : null}
              {actions.onRemoveImage ? (
                <Button variant="text" size="sm" disabled={model.busy} onClick={actions.onRemoveImage}>
                  移除图片，改用 mobé
                </Button>
              ) : null}
            </div>
            {model.upload ? (
              <div className="avatar-page__upload">
                {model.upload.state === 'running' ? (
                  <ProgressBar value={model.upload.sentBytes} max={Math.max(1, model.upload.totalBytes)} label="上传进度" />
                ) : null}
                <p className="avatar-page__note" role="status">{model.progressText}</p>
                {actions.onCancelUpload ? (
                  <Button variant="ghost" size="sm" onClick={actions.onCancelUpload}>取消上传</Button>
                ) : null}
              </div>
            ) : null}
          </section>
        ) : null}
        {actions.onShape && actions.onHue ? (
          <section className="avatar-page__section" aria-label="mobé">
            <h2 className="avatar-page__heading">{model.mobeTitle}</h2>
            <div className="avatar-page__choices" role="group" aria-label="形状">
              {MOBE_SHAPES.map((shape) => (
                <Button
                  key={shape.id}
                  variant={model.look.shape === shape.id ? 'primary' : 'secondary'}
                  size="sm"
                  aria-pressed={model.look.shape === shape.id}
                  disabled={model.busy}
                  onClick={() => actions.onShape?.(shape.id)}
                >
                  {shape.label}
                </Button>
              ))}
            </div>
            <div className="avatar-page__choices" role="group" aria-label="颜色">
              {MOBE_HUES.map((hue) => (
                <Button
                  key={hue.id}
                  variant={model.look.hue === hue.id ? 'primary' : 'secondary'}
                  size="sm"
                  aria-pressed={model.look.hue === hue.id}
                  disabled={model.busy}
                  onClick={() => actions.onHue?.(hue.id)}
                >
                  {hue.label}
                </Button>
              ))}
            </div>
            <p className="avatar-page__note">{MOBE_NOTE}</p>
          </section>
        ) : null}
        {actions.onDone ? (
          <div className="avatar-page__footer">
            <Button variant="primary" loading={model.saving} disabled={model.busy} onClick={actions.onDone}>完成</Button>
          </div>
        ) : null}
      </div>
    </ShellPage>
  );
}
