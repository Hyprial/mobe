import { expect, it } from 'vitest';
import { contractExamples } from '../../../src/dev/contract-mock';
import { type NoticeItem, type NotificationsPort } from '../../../src/features/notifications/impl/notifications-api';
import { notificationsStoreFor } from '../../../src/features/notifications/impl/notifications-store';

const template = (contractExamples('notifications.list').find(e => e.name === 'three-kinds')?.result as {items: NoticeItem[]}).items.find(item => item.kind === 'org-member-joined')!;
const events = Array.from({length: 25}, (_,i) => ({...template, id:'item-'+(25-i), seq:25-i, unseen:true}));
const refused = { status:'error' as const, code: null };
const pass = (unseenCount:number) => ({status:'ok' as const, value:{unseenCount}});
const first = events[0].id;
const later = events.at(-1)!.id;

function lab() {
  let release!: () => void;
  const wait = new Promise<void>(resolve => { release=resolve; });
  let releaseList!: () => void;
  const listWait = new Promise<void>(resolve => { releaseList=resolve; });
  const calls: unknown[] = [];
  const state = { batchError:false, holdSingle:false, holdList:false, listError:false, count:25 };
  const port:NotificationsPort = {
    status: async () => pass(state.count),
    list: async params => {
      if (state.holdList && !params.cursor) await listWait;
      return state.listError ? refused : {status:'ok',value: params.cursor
        ? {items:events.slice(20), nextCursor:null} : {items:events.slice(0,20), nextCursor:'page-2'}};
    },
    seen: async params => {
      calls.push(params);
      if (params.throughSeq !== undefined) return state.batchError ? refused : pass(0);
      if (state.holdSingle) await wait;
      return pass(24);
    }
  };
  const store=notificationsStoreFor(port);
  function click(id:string) {
    const token=store.presentationToken(id);
    return () => store.markSeenWhenReady(id, () => token !== null && store.isPresentationTokenCurrent(token,id));
  }
  return {store, state, click, calls, release, releaseList};
}


it('queues a presented row during same-filter reload and marks it after the refreshed list is ready',async()=>{
  const {store, state, calls, releaseList}=lab();
  await store.load(true);
  state.holdList=true;
  const refresh=store.load(true);
  store.markSeenWhenReady(first, () => {
    const token=store.presentationToken(first);
    return token !== null && store.isPresentationTokenCurrent(token, first);
  });
  expect(calls).toEqual([]);
  releaseList();
  await refresh;
  expect(calls).toEqual([{eventId:first}]);
});

it('allows a fresh user click after a batch failure via the same token gate as the controller',async()=>{
  const {store, state, click, calls}=lab();
  await store.load(true);
  state.batchError=true;
  await store.markAllSeen();
  expect(store.get().items[0].unseen).toBe(true);
  click(first)();
  expect(calls).toEqual([{throughSeq:25},{eventId:first}]);
});
it('does not let a click captured before a failed batch acknowledgement mark the row',async()=>{
  const {store,state,click,calls}=lab();
  await store.load(true);
  const present=click(first);
  state.batchError=true;
  await store.markAllSeen();
  present();
  expect(calls).toEqual([{throughSeq:25}]);
});
it('a successful batch through 25 also covers a pending click from the previously loaded second page',async()=>{
  const {store, click, calls}=lab();
  await store.load(true);
  await store.loadMore();
  expect(store.presentationToken(later)).not.toBeNull();
  const present=click(later);
  await store.load(true);
  await store.markAllSeen();
  present();
  expect(calls).toEqual([{throughSeq:25}]);
});
it('keeps all 24 unseen items when the 20-item first page was refreshed before a single receipt',async()=>{
  const {store, state, release}=lab();
  await store.refreshStatus();
  await store.load(true);
  state.holdSingle=true;
  const one=store.markSeen(first);
  await store.load(true);
  release();
  await one;
  expect(store.get().items).toHaveLength(19);
  expect(store.get().nextCursor).toBe('page-2');
  expect(store.get().unseenCount).toBe(24);
});
it('lets a successful status clear the badge after a failed list with stale post-mutation rows',async()=>{
  const {store,state}=lab();
  await store.load(true);
  await store.markSeen(first);
  await store.load(true);
  state.listError=true;
  await store.load(true);
  state.count=0;
  await store.refreshStatus();
  expect(store.get().status).toBe('error');
  expect(store.get().unseenCount).toBe(0);
});
for(const before of [true,false])it('drains a real second-page presentation '+(before?'during':'after')+' same-filter reload once',async()=>{
  const {store,click,calls}=lab();
  await store.load(true);
  await store.loadMore();
  const present=click(later);
  const refresh=store.load(true);
  if(before)present();
  await refresh;
  if(!before)present();
  expect(calls).toEqual([{eventId:later}]);
});
