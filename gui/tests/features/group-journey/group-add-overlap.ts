import { vi } from 'vitest';
import { GroupAdminController, type GroupDetail } from '../../../src/features/chat-channels';

export const overlaps = ['merged', 'superseded', 'unresolved'];

export function overlapFirstAdd(stage: string, snapshot: GroupDetail, prepare: (read: Promise<GroupDetail>) => void) {
  if (!overlaps.includes(stage)) return;
  let finish!: () => void;
  const raw = new Promise<GroupDetail>(resolve => { finish = () => resolve(snapshot); });
  let reading: Promise<GroupDetail | null> | undefined;
  const first = GroupAdminController.prototype.addMember;
  const spy = vi.spyOn(GroupAdminController.prototype, 'addMember').mockImplementationOnce(
    async function (this: GroupAdminController, ...args) {
      const receipt = first.apply(this, args);
      prepare(raw);
      const refresh = () => this.loadMembers(snapshot.conversationId, { background: true });
      reading = refresh();
      const result = await receipt;
      if (stage === 'superseded') await refresh();
      if (stage !== 'unresolved') {
        finish();
        await reading;
      }
      return result;
    },
  );
  return async () => {
    spy.mockRestore();
    finish();
    await reading;
  };
}
