export function sameExchange({ thread, inbox, target }, rows, { mid, question, answer, reply }) {
  if (!thread || !inbox || !target || inbox === target || !mid || !reply?.id ||
      mid === reply.id || reply.ack !== true || reply.original !== mid) return false;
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
  return source.visible === true && source.messageId === exchange.mid && source.excerpt === exchange.question;
}
