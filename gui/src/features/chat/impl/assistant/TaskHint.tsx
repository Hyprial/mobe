import { useState } from 'react';
import { readNavigationValue, writeNavigationValue } from '../../../../lib/navigation-state';
import { Button } from '../../../../components/primitives';
import type { ChatItem } from '../message/message-view-model';

type Task = 'todo' | 'packing';

export function firstTaskReply(items: readonly ChatItem[]) {
  let task: Task | null = null;
  for (const item of items) {
    if (item.kind !== 'message') continue;
    if (item.delivery || item.bodyNotRecorded || item.recap) { task = null; continue; }
    if (item.author === 'me') {
      task = /行李|打包清单/.test(item.text) ? 'packing' : /待办|排个顺序/.test(item.text) ? 'todo' : null;
    } else if (task && item.text.trim()) return { task, id: item.id };
  }
  return null;
}

export interface TaskHintProps {
  readonly owner: string;
  readonly task: Task;
  readonly create: (task: Task) => void;
}

export function TaskHint({ owner, task, create }: TaskHintProps) {
  const [hidden, setHidden] = useState(() => readNavigationValue('dismissedTaskHint') === owner);
  if (hidden) return null;
  return <section className="task-hint" aria-label="创建任务 Agent 提示">
    <p>把这类任务交给专门的助手。创建时只预填名称和职责，不带入私聊记录。</p>
    <Button size="sm" onClick={() => create(task)}>{task === 'todo' ? '创建待办助手' : '创建行李助手'}</Button>
    <Button size="sm" variant="text" onClick={() => {
      setHidden(true);
      writeNavigationValue('dismissedTaskHint', owner);
    }}>以后再说</Button>
  </section>;
}
