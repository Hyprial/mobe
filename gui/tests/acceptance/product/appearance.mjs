import { CONNECTED_READY } from '../support/home.mjs';
import { checkDesktop, settings } from './desktop.mjs';

async function choices(page) {
  await settings(page);
  await page.getByRole('button', { name: /^外观/ }).click();
  const group = page.getByRole('radiogroup', { name: '外观' });
  await group.waitFor();
  return group;
}

async function selected(page, theme, name) {
  const radio = page.getByRole('radio', { name });
  return await radio.isVisible() && await radio.isChecked()
    && await page.locator('html').getAttribute('data-theme') === theme;
}

await checkDesktop('F32.01', async (page, checks, _, open) => {
  const group = await choices(page);
  await group.getByText('深色', { exact: true }).click();
  checks.action = await selected(page, 'dark', '深色') ? 'PASS' : 'FAIL';
  await page.close();
  page = await open();
  await page.locator(CONNECTED_READY).waitFor();
  checks.immediate = await page.locator('html').getAttribute('data-theme') === 'dark' ? 'PASS' : 'FAIL';
  const reopened = await choices(page);
  checks.reopen = await selected(page, 'dark', '深色') ? 'PASS' : 'FAIL';
  const style = await reopened.evaluate(el => getComputedStyle(el).visibility);
  checks.outcome = style === 'visible' && await selected(page, 'dark', '深色') ? 'PASS' : 'FAIL';
  await reopened.getByText('浅色', { exact: true }).click();
  const reset = await selected(page, 'light', '浅色');
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.locator(CONNECTED_READY).waitFor();
  await choices(page);
  checks.recovery = reset && await selected(page, 'light', '浅色') ? 'PASS' : 'FAIL';
});
