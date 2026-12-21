/**
 * Decision record (main-agent line S3a, 2026-12-20; journey A1):
 * - In the main Agent's conversation on desktop and phone. During setup the heading sits beside the setup
 *   action when the stream is occupied by history. An empty stream already contains the setup action.
 * - Shows the harness prompt when the main Agent has none, the contact quick-action hint and the two quick
 *   actions. The contact picker opens in a dialog over the conversation and is the #1451 `PersonPicker` unchanged.
 */
import { Button, Dialog } from '../../../../components/primitives';
import { PersonPicker } from '../assistant/PersonPicker';
import type { ChatStatus } from '../chat-view-model';
import type { MainAgentChat } from './use-main-agent-chat';
import './main-agent.css';

export function MainAgentAssist({ assist, status }: { readonly assist: MainAgentChat; readonly status: ChatStatus }) {
  const { guidance, contact } = assist;
  const besideHistory = status === 'ready' || status === 'error';
  const showGuidance = !assist.settingUp || besideHistory || status === 'landing' || !guidance?.onOpen;
  return (
    <div className="main-agent-assist" data-main-agent-assist="true">
      {assist.settingUp && besideHistory && guidance && <strong>{guidance.title}</strong>}
      {showGuidance && guidance && (guidance.onOpen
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
