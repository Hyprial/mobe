/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §2.1, F §8.3, P2 avatar surface):
 * - The conversations module's own ports, built once per connection by `createPorts` from the client and the
 *   method access the capabilities use. The chat, send and group ports stay on the capabilities; only methods new
 *   to the rework come through here.
 * - Avatars go through the shared loader (`createAvatarPorts`); this slice only reads them.
 * - Recap, publish, unread, title and find ports join as their layers land; a field is undefined when the session
 *   catalog does not serve the method.
 */
import { createAvatarPorts, type AvatarPortInput, type AvatarPorts } from '../../avatar';

export interface ConversationPorts {
  readonly avatar: AvatarPorts;
}

export function createConversationPorts(input: AvatarPortInput): ConversationPorts {
  return { avatar: createAvatarPorts(input) };
}
