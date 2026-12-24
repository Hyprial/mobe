/**
 * The GUI's words for `HARNESS_BINARY_MISSING`, used for a start by hand and for `startupFailure` alike. The daemon
 * text is English and begins "<name> was not found"; only the name is taken from it. The address is the `tool-<name>`
 * help link of the entry document. Nothing retries after an install, so the text says to start by hand.
 */
export function missingProgramText(message: string): string {
  const name = /^(claude|codex|pi|agy) was not found/.exec(message)?.[1];
  const href = name ? document.getElementById(`tool-${name}`)?.getAttribute('href') : null;
  return `没找到 ${name ?? '所选运行程序'}，请先安装${href ? `：${href} ` : '。'}`
    + '（安装指引在当前设备页的「第三方依赖」）。装好后请手动启动这个 Agent；'
    + '如果已经装了，让 daemon 的 PATH 能找到它，然后重启 daemon。';
}
