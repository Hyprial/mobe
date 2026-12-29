export async function visibleText(locator) {
  if (await locator.count() !== 1 || !await locator.isVisible()) return null;
  return (await locator.innerText()).trim();
}

function value(label, prefix) {
  if (!label?.startsWith(prefix)) return '';
  return label.slice(prefix.length).replace(/^\s*[:：]?\s*/u, '').trim();
}

export function matchesPublication(by, audience, member, title) {
  if (!member?.trim() || !title?.trim()) return false;
  if (value(by, '发布人') !== member) return false;
  const visibility = value(audience, '可见范围');
  return visibility.startsWith(title) && visibility.slice(title.length).trim() === '的群成员';
}

export function samePublisher(row, post, user) {
  return Boolean(user) && row.from === user && row.author === user && row.publishedBy === user
    && post.author?.kind === 'user' && post.author.id === user
    && post.publishedBy?.kind === 'user' && post.publishedBy.id === user;
}

export async function clearedConversation(recent, conversationId) {
  if (await recent.count() !== 1 || !await recent.isVisible()) return false;
  return recent.evaluateAll((rows, id) => {
    if (rows.length !== 1) return false;
    const [row] = rows;
    return row.closest('[data-conversation-id]')?.dataset.conversationId === id
      && row.getAttribute('aria-current') === 'true'
      && row.querySelectorAll('.ui-list-row__badge > [aria-hidden="true"]').length === 0;
  }, conversationId);
}

export function ownsOpenMenu(trigger) {
  const id = trigger.getAttribute('aria-controls');
  if (!id || trigger.getAttribute('aria-expanded') !== 'true') return false;
  const card = trigger.closest('[data-block-key]');
  if (!card) return false;
  const targets = [...card.querySelectorAll('[id]')].filter(node => node.id === id);
  return targets.length === 1 && targets[0].querySelectorAll('[role="menu"]').length === 1;
}

export async function readOriginalPost(request, dropped, group, author) {
  if (dropped.length !== 1 || request.method() !== 'POST') return false;
  const [post] = dropped;
  if (post.method !== 'conversations.post' || post.request.params.conversationId !== group) return false;
  const id = post.response.result?.messageId;
  if (!id || !new URL(request.url()).pathname.endsWith('/conversations.history')) return false;
  if (request.postDataJSON()?.conversationId !== group) return false;
  const response = await request.response();
  if (response?.status() !== 200) return false;
  const body = await response.json();
  if (body?.ok !== true || !Array.isArray(body.result?.entries)) return false;
  const found = body.result.entries.filter(row => row.messageId === id);
  return found.length === 1 && found[0].conversationId === group && found[0].from === author;
}
