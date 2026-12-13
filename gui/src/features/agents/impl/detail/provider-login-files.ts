/**
 * Decision record (GUI rework F-d1, 2026-12-08): moved here unchanged from the
 * retired `features/agent-provider` (ordinary provider login file source,
 * 2026-11-05) because the Agent form and credentials tab still render the
 * per-harness login-file names, location hint and refusal copy. The file
 * chooser, its validation and reader had no remaining product caller and are
 * deleted. Per-Agent login files are not part of the new prototype; this module
 * goes with the Agent credential views when that page is rebuilt.
 */
export interface ProviderLoginFile { readonly filename: string; readonly contentBase64: string }

const PROVIDER_FILES: Readonly<Record<string, readonly string[]>> = Object.freeze({
  claude: Object.freeze(['.credentials.json']),
  codex: Object.freeze(['auth.json']),
  pi: Object.freeze(['auth.json', 'models-store.json']),
  agy: Object.freeze(['antigravity-oauth-token']),
});

export function providerLoginFileNames(provider: string): readonly string[] {
  return PROVIDER_FILES[provider] ?? [];
}

const PROVIDER_FILE_DIRECTORIES: Readonly<Record<string, string>> = Object.freeze({
  claude: '~/.claude',
  codex: '~/.codex',
  pi: '~/.pi/agent',
  agy: '~/.gemini/antigravity-cli',
});

export function providerLoginFileLocation(provider: string): string | null {
  const directory = PROVIDER_FILE_DIRECTORIES[provider];
  return directory === undefined
    ? null
    : `常见位置：${providerLoginFileNames(provider).map(name => `${directory}/${name}`).join('、')}。如果使用自定义配置目录，请到该目录查找并手动选择文件。`;
}

export function providerLoginFileMessage(error: unknown, provider: string): string {
  const code = error instanceof Error ? (error as { readonly code?: string }).code : undefined;
  if (code === 'LOGIN_FILES_CANCELLED') return '未选择登录文件';
  if (code === 'LOGIN_FILES_INVALID_NAME') {
    return `文件名应为 ${providerLoginFileNames(provider).join('、')}`;
  }
  if (code === 'LOGIN_FILES_WRONG_COUNT' || code === 'LOGIN_FILES_TOO_MANY') {
    return `请选择 ${providerLoginFileNames(provider).join('、')}`;
  }
  if (code === 'LOGIN_FILES_TOO_LARGE') return '登录文件过大';
  if (code === 'LOGIN_FILES_EMPTY_CONTENT') return '登录文件为空';
  return '登录文件读取失败';
}
