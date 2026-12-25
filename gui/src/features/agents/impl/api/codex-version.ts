/**
 * The daemon names a terminal Codex that is too old (#2930), as a warning of a start that worked or behind the message
 * of one that failed. Its sentence (OLD_CODEX_TEXT in the Codex adapter) holds both versions and the command, and this
 * module reads them from there: the page keeps no version of its own. Any other text gives null.
 */
const NOTICE = /Codex (\d+(?:\.\d+)+(?:-[\w.-]+)?) is too old for a terminal Agent: .* Update to Codex (\d+(?:\.\d+)+) or newer .*: (npm install -g @openai\/codex@latest)$/;

export function codexVersionText(detail: unknown): string | null {
  const found = typeof detail === 'string' ? NOTICE.exec(detail) : null;
  return found && `Codex ${found[1]} 版本太旧，在终端里可能起不来，或者状态显示不准。请按原来的安装方式更新到 ${found[2]} 或更新的版本，例如：${found[3]}`;
}
