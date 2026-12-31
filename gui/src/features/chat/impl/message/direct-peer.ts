import { createContext } from 'react';
import type { AvatarSubject } from '../../../../components/avatar';
import type { ChatItem } from './message-view-model';

export const DirectPeer = createContext<{
  avatar?: AvatarSubject;
  replyId?: string | null;
  onNewGroup?: () => void;
}>({});

export function groupRequestReply(items: readonly ChatItem[]) {
  const [request, reply] = items.filter(item => item.kind === 'message').slice(-2);
  if (request?.author !== 'me' || request.delivery || request.recap || reply?.author !== 'other' || reply.recap
    || reply.bodyNotRecorded || (reply.quote && reply.quote.messageId !== request.id)) return null;
  return /建群|(?:建|开|组|拉)(?:一个|个|一下)?[^。！？\n]{0,12}群/.test(request.text) ? reply.id : null;
}
