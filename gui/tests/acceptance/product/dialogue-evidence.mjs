function historyRows(rows) {
  return Array.isArray(rows) && rows.every(row => row !== null && typeof row === 'object');
}

export function sameExchange({ thread, inbox, target }, rows, { mid, question, answer, reply }) {
  if (!thread || !inbox || !target || inbox === target || !mid || !reply?.id ||
      mid === reply.id || reply.ack !== true || reply.original !== mid) return false;
  if (!historyRows(rows)) return false;
  const sent = rows.filter(r => r.messageId === mid || r.message === question);
  const received = rows.filter(r => r.messageId === reply.id || r.message === answer);
  if (sent.length !== 1 || received.length !== 1 || rows.indexOf(sent[0]) >= rows.indexOf(received[0])) return false;
  const matches = (row, id, text, from, to) => row.messageId === id && row.message === text &&
    row.conversationId === thread && row.from === from && row.to === to;
  return matches(sent[0], mid, question, inbox, target) && received[0].intent === 'reply' &&
    matches(received[0], reply.id, answer, target, inbox);
}

export function linkedQuestion(sources, exchange) {
  if (sources.length !== 1 || !exchange.mid || !exchange.question) return false;
  const [source] = sources;
  return source.visible === true && source.messageId === exchange.mid && source.excerpt === excerpt(exchange.question);
}

function excerpt(text) {
  return Array.from(text).slice(0, 120).join('');
}

export function quotedExchange(actors, rows, exchange) {
  if (!sameExchange(actors, rows, exchange)) return false;
  const link = rows.find(row => row.messageId === exchange.reply.id).replyTo;
  return link?.messageId === exchange.mid && link.from === actors.inbox && link.excerpt === excerpt(exchange.question);
}

export function olderQuestions(tail, older, prompts) {
  if (!historyRows(tail) || !historyRows(older) || prompts.length !== 2) return false;
  const questions = prompts.map(prompt => prompt.mid);
  const answers = prompts.map(prompt => prompt.reply.id).reverse();
  const ids = new Set([...questions, ...answers]);
  const sequence = (rows, expected) => {
    const actual = rows.map(row => row.messageId).filter(id => ids.has(id));
    return actual.length === expected.length && actual.every((id, i) => id === expected[i]);
  };
  return ids.size === 4 && sequence(older, questions) && sequence(tail, answers);
}

export function landed(rows, prompt) {
  return rows.length === 1 && rows[0].visible === true && rows[0].id === prompt.mid &&
    rows[0].text === prompt.question;
}

export function pagePadding(actors, rows, padding) {
  if (!historyRows(rows) || padding.size !== 50) return false;
  const fillers = rows.filter(row => padding.has(row.messageId));
  if (fillers.length !== padding.size || new Set(fillers.map(row => row.messageId)).size !== padding.size) return false;
  return fillers.every((row, i) => {
    const prior = fillers[i - 1];
    const ordered = !prior || prior.createdAtMs < row.createdAtMs ||
      (prior.createdAtMs === row.createdAtMs && prior.messageId < row.messageId);
    return Number.isSafeInteger(row.createdAtMs) && row.createdAtMs >= 0 && ordered &&
      row.message === padding.get(row.messageId) && row.conversationId === actors.thread &&
      row.from === actors.inbox && row.to === actors.target;
  });
}
