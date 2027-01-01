import assert from 'node:assert/strict';

export function deliveries(db, id, text) {
  return db.prepare(`
    WITH received AS (
      SELECT message_id, sender, recipient, conversation_id,
        CASE WHEN json_valid(CAST(payload AS TEXT))
             THEN json_extract(CAST(payload AS TEXT), '$.message') END AS message
        FROM inbox
    )
    SELECT * FROM received WHERE message_id = ? OR message = ?
  `).all(id, text);
}

export function grantPair(before, issued, facts) {
  const shared = before.filter(entry => entry.service?.name === 'team-grant');
  const retained = before.filter(entry => entry.service?.name === 'direct-grant');
  if (before.length !== 2 || shared.length !== 1 || retained.length !== 1 ||
      !Array.isArray(issued) || issued.length !== 2 || !issued.every(id => typeof id === 'string' && id.trim()) ||
      issued[0] === issued[1] || shared[0].grantId !== issued[0] || retained[0].grantId !== issued[1]) {
    facts.action = 'FAIL';
    return null;
  }
  return { shared: shared[0], retained };
}

export function onlyDelivery(stores, expected) {
  if (stores.length !== 3 || stores[0].length || stores[1].length || stores[2].length !== 1) return false;
  const [entry] = stores[2];
  return Boolean(expected.id && expected.peer && expected.sender && expected.legacy)
    && typeof expected.text === 'string' && expected.text.length > 0 && entry.message === expected.text
    && entry.message_id === expected.id && entry.sender === expected.sender
    && entry.recipient === expected.peer && entry.conversation_id === expected.legacy;
}

export function adviceVisible(samples) {
  return samples.some(({ text, visible, notice, inContent }) => visible && notice && !inContent &&
    /^原服务不可用，请核对账号和组织。?$/u.test(text?.trim()));
}

export function sameConversation(rows, id) {
  return Boolean(id) && rows.length === 1 && rows[0].visible && rows[0].id === id;
}

export function originalBubble(messages, expected) {
  if (!Array.isArray(messages) || !expected.id || !expected.text) return false;
  const matches = messages.filter(row => row.id === expected.id || row.text === expected.text);
  return matches.length === 1 && matches[0].visible === true &&
    matches[0].id === expected.id && matches[0].text === expected.text;
}

export function lostService(view, original, expected) {
  const matches = view.conversations.filter(row => row.conversationId === original);
  return Boolean(original) && view.mounted === true && view.refreshed === true &&
    view.selected && view.guidance && view.disabled && view.sameDocument &&
    originalBubble(view.messages, expected) && view.attempts === 1 && matches.length === 1 && matches[0].peer === expected.peer &&
    matches[0].legacyConversationId === expected.legacy && onlyDelivery(view.deliveries, expected);
}

export const probeText = '只检查发送状态，不发送';

export function sendingUnavailable(editable, enabled, draft) {
  if (editable.includes(true) && draft !== probeText) return false;
  if (editable.length > 1 || enabled.length > 1) return false;
  return enabled.length ? enabled[0] === false : !editable.includes(true);
}

function serviceView(frame, original, expected) {
  return frame.mounted === true && frame.sameDocument && sameConversation(frame.selected, original) &&
    originalBubble(frame.messages, expected) && adviceVisible(frame.notices);
}

export async function serviceSample({ targets, expected, original, snapshot, fill, inspect, attempts }) {
  return targets.confirm(async (_, current) => {
    const first = await snapshot();
    if (!serviceView(first, original, expected) || !current()) return false;
    const writable = first.editable.length === 1 && first.editable[0];
    let timeout;
    if (writable && first.draft !== probeText) {
      try {
        await fill(probeText);
      } catch (error) {
        if (error.name !== 'TimeoutError') throw error;
        timeout = error;
      }
    }
    const { conversations, deliveries } = await inspect();
    assert.ok(onlyDelivery(deliveries, expected));
    const frame = await snapshot();
    const sends = attempts();
    assert.equal(sends, 1);
    const same = serviceView(frame, original, expected);
    const readOnly = same && frame.editable.length <= 1 && !frame.editable.includes(true);
    if (timeout && current() && !readOnly) throw timeout;
    if (!same || timeout || (writable && readOnly)) return false;
    return lostService({
      ...frame, conversations, deliveries, attempts: sends, refreshed: current(),
      selected: sameConversation(frame.selected, original), guidance: adviceVisible(frame.notices),
      disabled: sendingUnavailable(frame.editable, frame.enabled, frame.draft),
    }, original, expected);
  });
}

export function targetRefresh(namesake, departed, org) {
  let current;
  const reset = () => { current = null; };
  function begin() {
    const request = { ready: false };
    current = request;
    return result => {
      if (current !== request) return;
      const rows = result?.result?.targets;
      if (result?.ok !== true || !Array.isArray(rows)) return;
      const retained = rows.filter(row => row?.targetUri === namesake.uri);
      const removed = rows.filter(row => row?.targetUri === departed.uri);
      request.ready = retained.length === 1 && retained[0].agentId === namesake.id &&
        retained[0].deliverable === true && Array.isArray(retained[0].orgs) && retained[0].orgs.includes(org) &&
        removed.length <= 1 && removed.every(row => row.agentId === departed.id && row.deliverable === false);
    };
  }
  async function confirm(sample) {
    const request = current;
    if (!request?.ready) return false;
    const matches = await sample(request, () => request === current && request.ready);
    return request === current && request.ready && matches === true;
  }
  return { begin, reset, ready: () => current?.ready === true, confirm };
}
