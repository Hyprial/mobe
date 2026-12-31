import assert from 'node:assert/strict';
import { call } from './rights.mjs';
import { canPreview, failure, validIssue, validPreview, withdrawn } from './evidence.mjs';

export async function invitations(lab, block) {
  const [owner, , target] = lab.peers;
  const { observer } = lab;
  const login = await call(observer, 'onboarding.status');
  const { orgs } = await call(observer, 'org.list');
  assert.ok(canPreview(lab, observer, login, orgs));
  const issue = async verifyAccount => {
    const issued = await call(owner, 'org.invite', { org: lab.org, verifyAccount }).catch(failure);
    if (!validIssue(lab, issued, verifyAccount ? 4 : 3, Date.now())) return null;
    return { link: issued.link, expires: Date.parse(issued.expiresAt) };
  };
  const verified = await issue(true);
  const original = await issue(false);
  const preview = async () => {
    if (!original || original.expires <= Date.now()) return null;
    return call(observer, 'org.join.preview', { link: original.link }).catch(failure);
  };
  const first = await preview();
  const before = validPreview(lab, first, original?.expires, Date.now());
  if (!before) block('action', original ? 'no verifiable pre-cancel invitation preview' : 'v3 issue unverified');
  else console.log('F08.02 unadmitted observer verified v3 preview before cancellation');
  return {
    async cancelled() {
      if (!before) return;
      const result = await preview();
      if (!result || ['UNVERIFIED', 'SERVICE_UNAVAILABLE'].includes(result.code)) {
        block('action', 'post-cancel invitation not readable');
        return;
      }
      assert.ok(validPreview(lab, result, original.expires, Date.now(), first.operationId));
      assert.ok(canPreview(lab, observer, await call(observer, 'onboarding.status'),
        (await call(observer, 'org.list')).orgs));
      console.log('F08.02 original invitation still previews after cancellation');
    },
    async revoked() {
      if (!verified || verified.expires <= Date.now()) {
        block('recovery', 'no still-unexpired pre-removal account invitation');
        return;
      }
      const result = await call(target, 'org.join', { link: verified.link }).then(
        () => 'accepted', error => failure(error).code,
      );
      assert.notEqual(result, 'accepted');
      if (!withdrawn(result, verified.expires, Date.now())) {
        block('recovery', 'pre-removal account invitation withdrawal unverified');
        return;
      }
      console.log('F08.02 unexpired account invitation withdrawn after removal');
    },
  };
}
