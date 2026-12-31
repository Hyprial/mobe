import { access, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

async function freshOffer(root, controls, stage) {
  await controls.before?.();
  await writeFile(join(root, 'defer-offer'), stage);
  const offered = await controls.check(stage, stage === 'first' ? '999.0.0' : '999.0.1');
  if (!offered) return offered;
  try {
    await access(join(root, 'defer-' + stage));
    return true;
  } catch (error) {
    if (error.code === 'ENOENT') return false;
    throw error;
  }
}

export async function checkDeferral(root, controls) {
  const report = { action: 'BLOCKED', outcome: 'BLOCKED', recovery: 'BLOCKED' };
  const save = () => writeFile(join(root, 'defer.json'), JSON.stringify(report));
  try {
    const offered = await freshOffer(root, controls, 'first');
    if (offered === null) {
      report.action = 'FAIL';
      return;
    }
    report.action = 'PASS';
    if (!offered) {
      report.outcome = 'FAIL';
      return;
    }
    await controls.leave();
    await controls.send();
    report.outcome = 'PASS';
    await save();
    report.recovery = await freshOffer(root, controls, 'second') ? 'PASS' : 'FAIL';
  } catch (error) {
    if (error.name !== 'TimeoutError') throw error;
  } finally {
    await rm(join(root, 'defer-offer'), { force: true });
    await save();
  }
}
