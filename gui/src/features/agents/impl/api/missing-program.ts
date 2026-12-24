/**
 * The GUI's words for `HARNESS_BINARY_MISSING`, used for a start by hand and for `startupFailure` alike. For a start
 * by hand the program name is the harness the caller asked for, because the daemon message is replaced on its way over
 * HTTP. Row data is not replaced, so a row takes the name from the first word of the recorded message: the refused
 * member may run a program other than the Agent's preferred or last one, and both may be empty. The address is the
 * `tool-<name>` help link of the entry document. Nothing retries after an install, so the text says to start by hand.
 */
export function missingProgramText(harness: unknown): string {
  const name = typeof harness === 'string' && ['claude', 'codex', 'pi', 'agy'].includes(harness) ? harness : null;
  const href = name ? document.getElementById(`tool-${name}`)?.getAttribute('href') : null;
  return `没找到 ${name ?? '所选运行程序'}，请先安装${href ? `：${href} ` : '。'}`
    + '（安装指引在当前设备页的「第三方依赖」）。装好后请手动启动这个 Agent；'
    + '如果已经装了，让 daemon 的 PATH 能找到它，然后重启 daemon。';
}

export const TERMINAL_KEY_TEXT = 'mobe 不会把 key 交给终端里的程序，启动未完成。请给这个 Agent 选 Magpie 模型，或用程序自己的登录；'
  + '带有服务秘钥的，还要先撤掉。在命令行运行 mobe agent start 加它的名字，可以看到具体原因和要做的事。';
export const TERMINAL_PROVIDER_TEXT = '终端里的程序用不了指定的模型供应商，启动未完成。Claude：给这个 Agent 选一个 Magpie 模型，再启动。agy：只能用自己的登录，请在命令行运行 mobe agent start 加它的名字，不要带 --provider。';
export const SEE_REASON_TEXT = '在命令行运行 mobe agent start 加它的名字，可以看到具体原因。';
