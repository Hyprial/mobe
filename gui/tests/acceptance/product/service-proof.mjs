export function onlyDelivery(stores, expected) {
  if (stores.length !== 3 || stores[0].length || stores[1].length || stores[2].length !== 1) return false;
  const [entry] = stores[2];
  return Boolean(expected.id && expected.peer && expected.sender && expected.legacy)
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
