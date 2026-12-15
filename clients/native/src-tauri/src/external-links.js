window.addEventListener('click', event => {
  if (!event.isTrusted || event.defaultPrevented || event.button !== 0) return;
  const link = event.composedPath().find(node => node instanceof HTMLAnchorElement && node.hasAttribute('href'));
  if (!link || link.hasAttribute('download')) return;
  if ((link.protocol !== 'http:' && link.protocol !== 'https:') || link.origin === location.origin) return;
  event.preventDefault();
  location.href = 'mobe-external://open/?' + new URLSearchParams({ url: link.href });
});
