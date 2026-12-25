/**
 * The daemon refuses a bound-model Pi Agent when this computer's Pi version is not proven. Its sentence
 * (PI_VERSION_TEXT in the Pi adapter) names the accepted versions and the install command, and this module reads
 * both from there: the page keeps no version list of its own. A failure saved by an earlier daemon carries only
 * the short reason, without versions; starting the Agent again brings the full sentence. Any other text gives
 * null, and the caller shows its general text; a sentence cut short or followed by more text counts as other text.
 */
const REFUSAL = /Unsupported Pi version\. A Pi Agent with a bound model needs Pi ([\d., or]+)\. Run: (npm install -g @earendil-works\/pi-coding-agent@(\d+(?:\.\d+)+))$/;
const SAVED = 'MODEL_COMBINATION_UNSUPPORTED: admission/sdk-version';

export function piVersionText(...details: readonly unknown[]): string | null {
  for (const detail of details) {
    const found = typeof detail === 'string' ? REFUSAL.exec(detail) : null;
    if (found) {
      const versions = found[1].replace(' or ', ', ').split(', ').join('、');
      return `本机的 Pi 版本不受支持，启动未完成。绑了模型的 Pi Agent 支持 Pi ${versions}，请安装 ${found[3]}：${found[2]}`;
    }
  }
  return details.some((detail) => typeof detail === 'string' && detail.includes(SAVED))
    ? '本机的 Pi 版本不受支持，启动未完成。重新启动这个 Agent，可以看到支持的版本和安装命令。' : null;
}
