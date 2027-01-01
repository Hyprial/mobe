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

export async function awaitMountedReply(sample, conversation, item, wait) {
  await wait(async () => {
    const { selected, answers } = await sample();
    if (selected.length !== 1 || selected[0] !== conversation || answers.length !== 1) return false;
    const [answer] = answers;
    return answer.id === item.reply.id && answer.visible === true && answer.text === item.answer &&
      linkedQuestion(answer.sources, item);
  }, 'answer with its quoted question in the selected conversation', 8500);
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

export function chatSnapshot({ owner, highlighted = false } = {}) {
  const chats = document.querySelectorAll('section[data-page="chat"]');
  const [chat] = chats;
  if (chats.length !== 1) return { mounted: false, messages: [] };
  const rows = chat.querySelectorAll(highlighted ? '.chat-message--highlight[data-message-id]' :
    '.chat-stream [data-message-id]');
  const messages = Array.from(rows, node => {
    const bubbles = node.querySelectorAll('.chat-message__bubble');
    const [bubble] = bubbles;
    const stream = node.closest('.chat-stream');
    if (bubbles.length !== 1 || !stream) return { id: node.dataset.messageId, visible: false };
    const area = bubble.getBoundingClientRect();
    const bounds = stream.getBoundingClientRect();
    const hit = document.elementFromPoint(area.left + area.width / 2, area.top + area.height / 2);
    return {
      id: node.dataset.messageId, text: bubble.innerText,
      visible: bubble.checkVisibility({ visibilityProperty: true, opacityProperty: true }) &&
        area.width > 0 && area.height > 0 && area.top >= Math.max(0, bounds.top) - 1 &&
        area.bottom <= Math.min(innerHeight, bounds.bottom) + 1 &&
        area.left >= Math.max(0, bounds.left) - 1 && area.right <= Math.min(innerWidth, bounds.right) + 1 &&
        bubble.contains(hit),
    };
  });
  const visible = node => node.isConnected && node.getClientRects().length > 0 &&
    node.checkVisibility({ visibilityProperty: true, opacityProperty: true });
  const streams = chat.querySelectorAll('.chat-stream');
  if (!owner || !visible(chat) || streams.length !== 1 || !visible(streams[0])) {
    return { mounted: false, messages };
  }
  const active = document.querySelectorAll('nav[aria-label="最近对话"] [data-conversation-id] [aria-current="true"]');
  const selected = Array.from(active, node => ({
    id: node.closest('[data-conversation-id]')?.dataset.conversationId,
    visible: visible(node),
  }));
  const notices = Array.from(chat.querySelectorAll('[role="alert"],[role="status"],[role="note"]'), node => ({
    text: node.innerText, notice: true, visible: visible(node),
    inContent: Boolean(node.closest('[data-message-id],textarea,[contenteditable="true"],.chat-quote-chip')),
  }));
  const controls = selector => Array.from(chat.querySelectorAll(selector))
    .filter(node => visible(node) && !node.closest('[data-message-id]'));
  const inputs = controls('textarea,[role="textbox"],[contenteditable="true"],input[aria-label="发消息"]');
  const buttons = controls('button,[role="button"],input[type="submit"]').filter(node => {
    const labels = node.getAttribute('aria-labelledby')?.split(/\s+/u)
      .map(id => document.getElementById(id)?.textContent).join(' ');
    const name = (node.getAttribute('aria-label') || labels || node.value || node.innerText)?.trim();
    if (name === '语音模式') return false;
    return node.matches('.chat-composer-float__send') || name === '发送' || name === '发送中';
  });
  const disabled = node => node.matches(':disabled') || Boolean(node.closest('[aria-disabled="true"]'));
  return {
    mounted: true, sameDocument: document === owner, selected, messages, notices,
    editable: inputs.map(node => !disabled(node) && !node.readOnly && node.getAttribute('aria-readonly') !== 'true'),
    draft: inputs[0]?.value ?? inputs[0]?.innerText,
    enabled: buttons.map(node => !disabled(node)),
  };
}
