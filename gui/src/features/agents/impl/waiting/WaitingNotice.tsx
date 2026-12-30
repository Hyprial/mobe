/**
 * What a program waits for and how to open its terminal (#2907). The sentence names the computer the Agent runs on, so
 * it is right on a phone too. Without a confirmed command it gives none. An Agent that waits for a model has no program
 * to open: its text opens the choice, or says where the choice is made when that page cannot be opened (#3026).
 */
import { Button, Notice } from '../../../../components/primitives';
import { WAITING_TEXT } from './waiting-text';

export function WaitingNotice({ text, command, name, onChooseModel }: {
  readonly text: string;
  readonly command: string | null;
  readonly name?: string;
  readonly onChooseModel?: () => void;
}) {
  const model = text === WAITING_TEXT.model;
  if (model && onChooseModel) {
    return <Notice tone="warning" role="status"><Button variant="text" size="compact" onClick={onChooseModel}>{text}</Button></Notice>;
  }
  return (
    <Notice tone="warning" role="status">
      {name ? `${name}：` : null}{text}。{model ? '请打开这个 Agent 的编辑页选择。' : command
        ? <>请在运行它的电脑上执行 <code>{command}</code></>
        : '请到运行它的电脑上处理。'}
    </Notice>
  );
}
