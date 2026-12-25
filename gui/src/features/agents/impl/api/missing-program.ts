/**
 * The GUI's words for `HARNESS_BINARY_MISSING`, used for a start by hand and for `startupFailure` alike. For a start
 * by hand the program name is the harness the caller asked for, because the daemon message is replaced on its way over
 * HTTP. Row data is not replaced, so a row takes the name from the first word of the recorded message: the refused
 * member may run a program other than the Agent's preferred or last one, and both may be empty. The address is the
 * `tool-<name>` help link of the entry document. Nothing retries after an install, so the text says to start by hand.
 * A command is written only where the member is known, because `mobe agent start` without `--member` starts the
 * Agent's own member, not the entry of its cell.
 */
function installStep(name: string | null): string {
  const href = name ? document.getElementById(`tool-${name}`)?.getAttribute('href') : null;
  return `请先安装${href ? `：${href} ` : '。'}（安装指引在当前设备页的「第三方依赖」）。装好后请手动启动这个 Agent；`
    + '如果已经装了，让 daemon 的 PATH 能找到它，然后重启 daemon。';
}

function programName(harness: unknown): string | null {
  return typeof harness === 'string' && ['claude', 'codex', 'pi', 'agy'].includes(harness) ? harness : null;
}

export function missingProgramText(harness: unknown): string {
  const name = programName(harness);
  return `没找到 ${name ?? '所选运行程序'}，${installStep(name)}`;
}

/** For a start by hand, where a saved program that is gone and a program not installed cannot be told apart. */
export function startMissingProgramText(harness: unknown): string {
  const name = programName(harness);
  return `没找到要启动的 ${name ?? '所选运行程序'}。这个成员如果保存了自己的启动程序，请把它放回原处再启动；否则${installStep(name)}`;
}

/** A row's recorded message about a saved program that is gone, with the two commands it names; else null. */
export function savedProgramGoneText(message: unknown): string | null {
  const found = /^The saved (\S+) program is gone\..*run '(mobe agent stop [^']+)', then '(mobe agent start [^']+)'\.$/
    .exec(String(message ?? ''));
  if (!found) return null;
  const [, program, stop, start] = found;
  return `保存的 ${program} 启动程序已经不在原处，启动未完成。请把它放回原处，再自己启动一次。`
    + '如果不再用它：下面的做法会停掉这个 Agent 的全部成员，清掉它们保存的启动设置，下次启动是新的会话。'
    + `在命令行先运行 ${stop}，再运行 ${start}。`;
}

const PREVIOUS_PROGRAM = new RegExp("mobe did not start '.*': (?:mobe cannot tell whether )?its previous program "
  + '\\((\\S+), process (\\d+|unknown)\\) (is still running|still runs|may still run|runs in a terminal)');
const START_AGAIN = '请两分钟后再启动一次；如果还是这样，请重启电脑后再启动。';

/** The daemon's message about a program that an earlier daemon left behind, in the GUI's words; else null. */
export function previousProgramText(message: unknown): string | null {
  const found = PREVIOUS_PROGRAM.exec(String(message ?? ''));
  if (!found) return null;
  const [, program, pid, state] = found;
  const named = `这个 Agent 的上一个程序（${program}${pid === 'unknown' ? '' : `，进程 ${pid}`}）`;
  const [reason, advice] = state === 'is still running' ? [`${named}还在运行，10 秒内没能结束`, START_AGAIN]
    : state === 'still runs' ? [`认不出${named}是否还在运行`, START_AGAIN]
    : state === 'may still run' ? [`${named}可能还在终端里运行，而 mobe 的终端服务没有回应`, START_AGAIN]
    : [`${named}在一个不是由 mobe 打开的终端里运行`, '请关掉那个终端，或重启电脑，然后再启动一次。'];
  return `${reason}，所以没有启动新的。消息都还在。${advice}`;
}

/** What a start by hand knows about itself. A row of the directory does not know which member was refused. */
export interface StartTarget {
  readonly harness?: string | null;
  readonly name?: string | null;
  readonly member?: string | null;
  readonly cwd?: string | null;
}

const PROGRAMS = ['claude', 'codex', 'pi', 'agy'];
const PLAIN = /^[A-Za-z0-9._-]+$/;
const ON_THE_AGENT_PAGE = '在 Agent 页面打开「启用」开关，可以看到原因。';

function argument(value: string): string {
  return PLAIN.test(value) ? value : `'${value.replaceAll("'", `'\\''`)}'`;
}

export function startCommand({ harness, name, member, cwd }: StartTarget): string {
  const program = harness && PROGRAMS.includes(harness) ? harness : '程序';
  return `mobe agent start ${program} --name ${name ? argument(name) : '名字'}`
    + (member ? ` --member ${argument(member)}` : '')
    + (cwd ? ` --cwd ${argument(cwd)}` : '');
}

export function seeReasonText(target?: StartTarget, what = '可以看到具体原因'): string {
  return target ? `在命令行运行 ${startCommand(target)}，${what}。` : ON_THE_AGENT_PAGE;
}

export function terminalKeyText(target?: StartTarget): string {
  const steps = target?.harness === 'agy'
    ? 'agy 用不了 Magpie 模型：请先撤掉它的 key 和服务秘钥，再用 agy 自己的登录。'
    : '请给这个成员选 Magpie 模型，或撤掉它的 key，用程序自己的登录；带有服务秘钥的，还要先撤掉。'
      + (target?.harness ? '' : 'agy 用不了 Magpie 模型，只能用自己的登录。');
  return `mobe 不会把 key 交给终端里的程序，启动未完成。${steps}${seeReasonText(target, '可以看到具体原因和要做的事')}`;
}

function clearArgsCommand({ harness, name }: StartTarget): string {
  return `mobe agent args clear ${name ? argument(name) : '名字'} ${harness && PROGRAMS.includes(harness) ? harness : '程序'}`;
}

/** Saved arguments come back at every start, so the text names the command that removes them, and its cost. */
export function startArgsText(target: StartTarget = {}): string {
  return '启动参数未通过校验，启动未执行。如果这次没有填参数，就是保存在这个 Agent 上的参数有问题：'
    + `在命令行运行 ${clearArgsCommand(target)}，会清掉它为这个程序保存的全部启动参数，然后再启动。`;
}

export function terminalProviderText(target?: StartTarget): string {
  const head = '终端里的程序用不了指定的模型供应商，启动未完成。';
  if (!target) return head + ON_THE_AGENT_PAGE;
  if (target.harness === 'claude') return `${head}请给这个成员选一个 Magpie 模型，再启动。`;
  if (target.harness === 'agy') return `${head}agy 只能用自己的登录，请在命令行运行 ${startCommand(target)}，不要带 --provider。`
    + `如果还是这样，是保存的启动参数里带了供应商：先运行 ${clearArgsCommand(target)}，会清掉保存的全部启动参数。`;
  return `${head}请给这个成员换一个模型，再启动。`;
}
