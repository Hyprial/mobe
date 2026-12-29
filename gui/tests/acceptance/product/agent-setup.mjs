/** Isolated people, two independently created organisations, a local Agent and a pre-existing group. */
import { randomUUID } from 'node:crypto';
import { openTargetChat, chatPage } from '../support/browser.mjs';
import { button, desktop, from } from './journey.mjs';

export const name = 'project-helper';
export const other = 'project-peer';
export const duty = '只核对发布清单中的产品名称';
export const agentPanel = page => page.getByRole('complementary', { name, exact: true });
export const edit = page => page.getByRole('region', { name: '编辑 ' + name, exact: true });
export const tab = (scope, title) => scope.getByRole('tab', { name: title, exact: true });
export const writeMethods = ['service.grant', 'network.expose', 'orgfs.write', 'adapter.start', 'agent.start'];

export async function panel(page) {
  await openTargetChat(page, name);
  await button(chatPage(page), '打开对象面板').click();
  await agentPanel(page).waitFor();
  return agentPanel(page);
}

export async function editor(page) {
  const current = await panel(page);
  await button(current, '编辑资料').click();
  await edit(page).waitFor();
  return edit(page);
}

export async function pair(ipc) {
  const { agent } = await ipc('agent.create', { name });
  const second = (await ipc('agent.create', { name: other })).agent;
  const actors = (await ipc('targets', { kind: 'agent' })).targets;
  const uri = id => actors.find(row => row.agentId === id).targetUri;
  const inbox = (await ipc('targets', { kind: 'user' })).targets.find(t => t.status === 'local-inbox').targetUri;
  return { agent, second, target: uri(agent.agentId), alternate: uri(second.agentId), inbox };
}

export async function agents(visit, extra = {}) {
  return desktop({
    options: { registryDouble: true, env: { MOBE_USER_ID: undefined, MOBE_SENDER_AUTH_MODE: 'observe' } },
    seed: async ipc => {
      const orgs = [];
      for (const label of ['测试一组', '测试二组']) {
        orgs.push(await ipc('org.create', { name: label, spaceId: randomUUID() }));
      }
      const identities = await pair(ipc);
      const { conversationId } = await ipc('conversations.create', {
        from, title: '原有群', members: [identities.agent.agentId], idempotencyKey: randomUUID(),
      });
      return { orgs, conversationId, ...identities };
    },
    ...extra,
  }, visit);
}
