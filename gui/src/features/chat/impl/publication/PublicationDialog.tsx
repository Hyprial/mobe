import { useId, useRef } from 'react';
import { Dialog, Field } from '../../../../components/primitives';
import type { PublicationModel } from './use-publication';
import './publication.css';

export function PublicationDialog({ model }: { readonly model: PublicationModel }) {
  const id = useId();
  const body = useRef<HTMLTextAreaElement>(null);
  const { busy, locked, allowed, cancel, confirm } = model;
  return (
    <Dialog open title="发动态" onClose={cancel} initialFocusRef={body}
      closeOnEscape={!busy} closeOnBackdrop={!busy}
      actions={[
        { label: '取消', onClick: cancel, variant: 'ghost', disabled: busy },
        { label: '确认发布', onClick: () => void confirm(), variant: 'primary',
          disabled: !allowed || !model.text.trim() || busy, loading: busy },
      ]}>
      <div className="chat-publication">
        <div className="chat-publication__context">
          <span>发布人　{model.author}</span>
          <span>可见范围　{model.title} 的群成员</span>
        </div>
        {model.source && <blockquote>{model.source}</blockquote>}
        <Field htmlFor={id} label="正文">
          <textarea id={id} ref={body} rows={5} value={model.text} readOnly={locked}
            placeholder="写下要分享的内容" onChange={e => model.change(e.currentTarget.value, model.tags)} />
        </Field>
        <Field htmlFor={id + '-tags'} label="标签" hint="选填，用逗号或空格分隔">
          <input id={id + '-tags'} value={model.tags} readOnly={locked}
            onChange={e => model.change(model.text, e.currentTarget.value)} />
        </Field>
        {!allowed && <span role="status">当前无法发布到动态，可以先保存草稿。</span>}
        {model.notice && <span role="status">{model.notice}</span>}
      </div>
    </Dialog>
  );
}
