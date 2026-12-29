/** Run against the installed wheel in the product runner's isolated environment. Keep credentials off the wire. */
import { execFile } from 'node:child_process';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { PYTHON, REPO_ROOT } from '../support/home.mjs';

export async function sharedPost({ quotes = false, draft = false, comment = false } = {}) {
  const env = Object.fromEntries([
    'HOME', 'TMPDIR', 'LANG', 'PATH', 'MOBE_BIN', 'MOBE_PRODUCT_PACKAGES', 'MOBE_BROWSER_EXECUTABLE',
    'MOBE_NETWORK_ISOLATED', 'MOBE_DAEMON_AUTOSTART', 'MOBE_SERVICE_AUTOINSTALL', 'PYTHONDONTWRITEBYTECODE',
  ].filter(key => process.env[key]).map(key => [key, process.env[key]]));
  try {
    const script = join(REPO_ROOT, 'contract/e2e/product/shared_feed.py');
    const mode = draft ? '--draft' : quotes ? '--quotes' : comment ? '--comment' : null;
    const args = mode ? [script, mode] : [script];
    const { stdout } = await promisify(execFile)(PYTHON, args, {
      cwd: REPO_ROOT, env, timeout: 540_000, maxBuffer: 1_000_000,
    });
    const result = JSON.parse(stdout.trim().split('\n').at(-1));
    if (!draft) console.log('two-account visibility', result.stage, result.samples);
    if (quotes) console.log('chat quote visibility before removal', result.chatQuotes);
    return result;
  } catch (error) {
    const reason = error.stderr?.match(/shared post prerequisite (\w+)/)?.[1];
    console.log('two-account prerequisite unavailable', reason ?? error.name);
    return { stage: 'unavailable' };
  }
}
