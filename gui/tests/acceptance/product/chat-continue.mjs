import { dialogue } from './chat-session.mjs';

await dialogue('F21.02', [
  ['依次编号红茶与咖啡', '一是红茶，二是咖啡。'],
  ['沿用这两个名字，顺序反过来', '一是咖啡，二是红茶。'],
]);
