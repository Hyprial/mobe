import { dialogue } from './chat-session.mjs';

await dialogue('F21.03', [
  ['列出两种饮品', '两种饮品是红茶和咖啡。'],
  ['新任务，列出两种水果', '两种水果是蓝莓和草莓。'],
]);
