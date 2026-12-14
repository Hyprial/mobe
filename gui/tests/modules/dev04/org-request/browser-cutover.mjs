import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { chromium } from 'playwright-core';
import { startGuiServer } from '../../../../scripts/serve.mjs';
import { browserExecutable } from '../../../support/browser.mjs';
import { openContractMockView, startContractMock } from '../../../support/contract-mock-gui.mjs';
import { openOrgDialog } from '../../../acceptance/org/org-page.mjs';

const contract = JSON.parse(await readFile(new URL('../../../../../contract/daemon-request/openapi.json', import.meta.url)));
const route = '/daemon/request/org.request';
const input = contract.paths[route].post.requestBody.content['application/json'].examples.joined.value;
const orgId = '12345678-1234-4234-8234-123456789abc';

for (const mode of ['build', 'live-source']) {
  test(`organization request uses the directory UUID in ${mode}`, { timeout: 90_000 }, async () => {
    const live = mode === 'live-source'
      ? await startGuiServer({ mode: 'development', host: '127.0.0.1', port: 0, strictPort: true }) : undefined;
    let browser;
    try {
      browser = await chromium.launch({ executablePath: browserExecutable(), headless: true });
      for (const example of ['joined', 'wrong-space']) {
        const mock = await startContractMock({ cases: { 'org.request': example } });
        let view;
        let page;
        try {
          view = await openContractMockView(mock, { liveUpstream: live?.url });
          page = await browser.newPage();
          page.setDefaultTimeout(15_000);
          await page.goto(view.launchUrl(), { waitUntil: 'domcontentloaded' });
          const dialog = await openOrgDialog(page);
          await dialog.getByRole('tab', { name: '申请加入', exact: true }).click();
          await dialog.getByLabel('组织地址').fill(input.address);
          const [response] = await Promise.all([
            page.waitForResponse((response) => new URL(response.url()).pathname === route),
            dialog.getByRole('button', { name: '申请加入', exact: true }).click(),
          ]);
          assert.deepEqual(response.request().postDataJSON(), input);
          const body = await response.json();
          if (example === 'joined') {
            assert.equal(body.ok, true);
            assert.equal(body.result.org, 'group-renamed');
            assert.equal(body.result.spaceId, orgId);
            await dialog.getByRole('status').filter({ hasText: '已加入 renamed' }).waitFor();
          } else {
            assert.equal(body.ok, false);
            assert.equal(body.code, 'ORG_REQUEST_AUTHORITY_CHANGED');
            await dialog.getByRole('alert').getByText('请向组织所有者获取最新的组织地址').waitFor();
            assert.equal(await dialog.getByRole('button', { name: '完成', exact: true }).count(), 0);
          }
        } finally {
          await page?.close();
          await view?.close();
          await mock.close();
        }
      }
    } finally {
      await browser?.close();
      await live?.close();
    }
  });
}
