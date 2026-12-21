/**
 * Decision record (#1544, 2026-12-21; design gui-polls-and-write-locks, 验收):
 * - Real `mobe gui`, real daemon and Chromium. Counts are `agent.list` requests the page sent.
 * - A visible page left alone for 90 s sends at most two (the temporary 60 s safety reread). An Agent created over
 *   IPC reaches the DOM through the agents frame, well before a safety reread could show it. The daemon may report one
 *   creation as two changes more than 50 ms apart (seen in 6 of 16 creations), so one or two reads are accepted.
 * - An Agent created while the daemon restarts is shown after the page reconnects.
 * - `mobe:agent-directory-check` events are recorded; here no safety reread may find a change the frames missed.
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import { launchBrowser, openContacts } from '../support/browser.mjs';
import { startActualGui, stopChild } from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import { CONNECTED_READY, delay, driverEnabled, recordNotRun, withRoot } from '../support/home.mjs';

test('the Agent directory follows the daemon without polling', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('agent directory stream', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('gu-dir-', async (root) => {
    let daemon = await startRealDaemon(root);
    let browser;
    let gui;
    try {
      gui = await startActualGui({ root, driver: 'daemon' });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
      const reads = [];
      const subscriptions = [];
      page.on('request', (request) => {
        if (request.url().endsWith('/daemon/request/agent.list')) reads.push(Date.now());
        if (request.url().endsWith('/daemon/request/daemon.subscribe')) subscriptions.push(request.postDataJSON());
      });
      await page.addInitScript(() => {
        window.directoryChecks = [];
        window.addEventListener('mobe:agent-directory-check', (event) => window.directoryChecks.push(event.detail.changed));
      });
      await page.goto(gui.launchUrl);
      await page.locator(CONNECTED_READY).waitFor();
      await openContacts(page);
      const row = (name) => page.locator('[data-contacts-group="agents"]').getByText(name, { exact: true });
      await delay(3000);
      assert.equal(subscriptions.at(-1)?.agents, true);

      reads.length = 0;
      await delay(90_000);
      const idle = reads.length;
      assert.ok(idle <= 2, `expected at most 2 agent.list reads over 90 s idle, got ${idle}`);

      reads.length = 0;
      const created = Date.now();
      await ipcCall(daemon.socketPath, 'agent.create', { name: 'framed' });
      await row('framed').waitFor({ timeout: 5000 });
      const shownMs = Date.now() - created;
      await delay(1500);
      assert.ok(reads.length >= 1 && reads.length <= 2, `expected 1 or 2 reads for one created Agent, got ${reads.length}`);

      await stopChild(daemon.child);
      daemon = await startRealDaemon(root, { prepareHome: false });
      await ipcCall(daemon.socketPath, 'agent.create', { name: 'restarted' });
      await row('restarted').waitFor({ timeout: 45_000 });

      const checks = await page.evaluate(() => window.directoryChecks);
      assert.deepEqual(checks.flat(), []);
      process.stdout.write(`PASS agent-directory idle90s=${idle} shownMs=${shownMs} checks=${checks.length}\n`);
    } finally {
      await browser?.close();
      if (gui) await stopChild(gui.child);
      await stopChild(daemon.child);
    }
  });
});
