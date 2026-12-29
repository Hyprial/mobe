export const forbidden = method => method === 'auth.logout'
  || (method.startsWith('mobile.pair.') && method !== 'mobile.pair.status');

export function currentDevice(text, current) {
  const ids = text.match(/(?<![\w.-])d\.[a-f0-9]{32}(?![\w.-])/g) ?? [];
  return text.includes(current.name) && ids.length > 0 && ids.every(id => id === current.node);
}

export function distinctDesktops(first, second) {
  return first.owner === second.owner && first.name === second.name
    && ['node', 'binding', 'epoch', 'phone'].every(key => first[key] && second[key] && first[key] !== second[key]);
}

export function localBinding(status, current) {
  if (!Array.isArray(status?.bindings) || status.bindings.length !== 1) return false;
  const [binding] = status.bindings;
  return status.pending === null && status.generation === current.generation
    && binding?.bindingId === current.binding && binding?.status === 'ACTIVE'
    && binding.installationName === current.phone && binding.revokedAtMs === null;
}

export function unchanged(before, after, methods) {
  return ['owner', 'name', 'node', 'binding', 'epoch', 'phone', 'generation'].every(key =>
    before[key] != null && before[key] === after[key]) && !methods.some(forbidden);
}
