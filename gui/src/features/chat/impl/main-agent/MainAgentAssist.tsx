/**
 * Decision record (main-agent line S3a, 2026-12-20; journey A1):
 * - Drawn by the one chat view above the composer in the main Agent's conversation only, on desktop and phone.
 * - Shows the harness prompt when the main Agent has none, the contact quick-action hint and the two quick
 *   actions. The contact picker opens in a dialog over the conversation and is the #1451 `PersonPicker` unchanged.
 */
import { Button, Dialog } from '../../../../components/primitives';
import { PersonPicker } from '../assistant/PersonPicker';
import type { MainAgentChat } from './use-main-agent-chat';
import './main-agent.css';

export function MainAgentAssist({ assist }: { readonly assist: MainAgentChat }) {
  const { guidance, contact } = assist;
  return (
    <div className="main-agent-assist" data-main-agent-assist="true">
      {guidance && (guidance.onOpen
        ? <Button variant="secondary" size="sm" className="main-agent-assist__harness" onClick={guidance.onOpen}>{guidance.label}</Button>
        : <p className="main-agent-assist__harness" role="note">{guidance.label}</p>)}
      {assist.contactHint && <p className="main-agent-assist__hint">写下「给小林发消息：明天十点见」，在私聊里确认发送。</p>}
      {(assist.onContact || assist.onNewGroup) && <div className="main-agent-assist__actions">
        {assist.onContact && <Button variant="ghost" size="sm" onClick={assist.onContact}>给联系人发消息</Button>}
        {assist.onNewGroup && <Button variant="ghost" size="sm" onClick={assist.onNewGroup}>新建群聊</Button>}
      </div>}
      <Dialog open={contact !== null} title="确认联系人" onClose={assist.onContactBack} className="assistant-dialog">
        {contact && <PersonPicker draft={contact.draft} recap={contact.recap} automatic={contact.automatic}
          onBack={assist.onContactBack} onOpen={assist.onContactOpen} />}
      </Dialog>
    </div>
  );
}
