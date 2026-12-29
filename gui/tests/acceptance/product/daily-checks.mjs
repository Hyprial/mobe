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
