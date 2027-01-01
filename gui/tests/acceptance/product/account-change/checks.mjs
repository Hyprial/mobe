export function bindingConflict(operation, id, other, issuer) {
  const error = operation?.error;
  return operation?.operationId === id && operation.kind === 'login' && operation.state === 'failed'
    && error?.code === 'IDENTITY_CONFLICT' && error.data?.reason === 'home-bound-to-another-account'
    && error.data.loginUserId === other && error.data.issuer === issuer;
}

export function canPreview(params, org) {
  return params?.org === org && Object.keys(params).length === 1;
}

export function noPriorContent({ text, values, controls }, markers) {
  return text.trim().length > 0 && controls === 0
    && [text, ...values].every(value => markers.every(marker => !value.includes(marker)));
}
