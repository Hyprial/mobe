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
    /(?:核对|检查|确认)[^。！？\n]{0,16}账号/.test(text));
}

export function sameConversation(rows, id) {
  return Boolean(id) && rows.length === 1 && rows[0].visible && rows[0].id === id;
}
