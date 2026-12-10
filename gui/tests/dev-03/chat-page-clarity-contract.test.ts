/**
 * Decision record (chat UI clarity, 2026-11-16):
- These are static source guards for the chat layout decisions: a target role
  that is only the address is kept off the narrow list column (the full address
  stays in object information), the conversation heading and composer own their
  separation, and the mobile page must not add a second bottom reservation on
  top of the one the shell already gives the fixed navigation.
- They do not replace the rendered browser check; screenshots and measured
  heights for this change live in docs/notes/chat-ui-clarity-2026-11-16.
Decision record (GUI rework P1 layer G, 2026-12-09):
- The old chat workspace and its stylesheet are deleted. The list-column role, the heading/composer hairlines and
  the system-message detail block were rules of that workspace: the new view has no target list column (recents
  live in the sidebar), a floating composer, and event rows instead of a details block, so those three guards go.
  The bottom-space rule of the shell stylesheet is unchanged and stays guarded.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

const read = (path: string) => readFileSync(resolve(process.cwd(), path), 'utf8');
const appCss = read('src/styles/app.css');

describe('chat page clarity contract', () => {
  it('does not reserve the intermediate and mobile bottom space twice', () => {
    const narrow = appCss.slice(appCss.indexOf('@media (max-width: 979px)'));
    const rule = narrow.match(/\.page-chat\s*\{([^}]*)\}/)?.[1] ?? '';
    expect(rule).toContain('display: flex;');
    expect(rule).toContain('height: 100%;');
    expect(rule).not.toContain('padding-bottom');
  });
});
