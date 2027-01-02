/** F26.04. Both devices must independently locate both posts before either original membership ends. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { bar, button, feedPage, postCard } from './journey.mjs';
import { admission, history, pairedProduct, requireLab, until } from './paired-session.mjs';
import {
  admissionStatus, expectedRoster, membershipRefusal, verifyDenial, verifyReceipt, verifyRoster,
} from './paired-membership.mjs';
import { openList } from './post-room.mjs';

const matches = ({ conversationId, blockId }) => row =>
  row.conversationId === conversationId && row.blockId === blockId;

async function send(sender, conversationId, message, kind = 'message') {
  const { messageId } = await sender.call('conversations.post', {
    conversationId, message, summary: message, kind, idempotencyKey: randomUUID(),
  });
  requireLab(messageId);
  return messageId;
}

async function list(reader) {
  const { items, nextCursor } = await reader.call('feed.blocks.list', { list: 'all', limit: 50 });
  requireLab(!nextCursor);
  return items;
}

async function located(reader, posts) {
  const items = await list(reader);
  for (const post of posts) {
    const rows = items.filter(matches(post));
    if (rows.length !== 1 || rows[0].message !== post.message) return false;
    const { conversationId, blockId } = post;
    const { item } = await reader.call('feed.blocks.get', { conversationId, blockId });
    if (!matches(post)(item) || item.message !== post.message || item.ref !== rows[0].ref || !item.ref) return false;
    if (!matches(post)(await reader.call('feed.blocks.ref.resolve', { ref: item.ref }))) return false;
    if (post.ref && post.ref !== item.ref) return false;
    post.ref = item.ref;
  }
  return true;
}

async function publish({ pair, sender, creator, groups, member }) {
  const issued = [];
  if (sender) {
    for (const [i, conversationId] of groups.entries()) {
      issued.push(await send(sender, conversationId, pair.marker + ' feed ' + i, 'recap'));
    }
  }
  const rows = await until(() => Promise.all(groups.map(id => history(member, id))),
    all => all.every(lines => lines.length), 100000);
  const marker = rows[0][0]?.message?.match(/^(mobe-pair-[0-9a-f]{32}) feed 0$/)?.[1];
  requireLab(marker);
  const posts = groups.map((conversationId, i) => {
    const message = marker + ' feed ' + i;
    const entries = rows[i].filter(row => row.message === message && row.from === creator);
    requireLab(entries.length === 1 && entries[0].messageId);
    const blockId = entries[0].messageId;
    requireLab(!sender || (marker === pair.marker && blockId === issued[i]));
    return { conversationId, blockId, message };
  });
  if (sender) {
    for (const { conversationId, blockId } of posts) {
      const result = await sender.call('feed.blocks.publish', { conversationId, blockId, published: true });
      requireLab(result.published === true);
    }
    requireLab(await located(sender, posts));
  }
  return { posts, marker };
}

async function recover(member, complete = true) {
  const query = { limit: 50 };
  const result = await until(async () => {
    const page = await member.call('feed.blocks.recover', query);
    if (page.ticket) query.ticket = page.ticket;
    return page;
  }, page => page.state !== 'syncing');
  if (complete) requireLab(result.state === 'complete' && !result.nextCursor);
  return result.items;
}

async function recoveredPosts(member, posts) {
  const rows = await recover(member, false);
  for (const post of posts) {
    const items = rows.filter(matches(post));
    if (items.length !== 1 || items[0].message !== post.message || !items[0].ref) return false;
    if (post.ref && post.ref !== items[0].ref) return false;
    post.ref = items[0].ref;
  }
  return true;
}

async function checkCards(page, posts) {
  await openList(page);
  await feedPage(page).waitFor();
  for (const post of posts) {
    const card = postCard(page, post);
    await card.waitFor();
    assert.ok((await card.innerText()).includes(post.message));
  }
}

async function original(lab, index) {
  const row = await admission(lab.member, lab.org, lab.groups[index]);
  const initial = lab.admissions[index];
  requireLab(row.joinId && row.joinId === initial.joinId && row.version === initial.version, 'groups');
  return { conversationId: row.conversationId, joinId: row.joinId, version: row.version };
}

async function beforeRemoval({ member, sender, creator, groups }) {
  const remaining = [];
  for (const conversationId of groups) {
    const view = await sender.call('conversations.get', { conversationId });
    requireLab(view.createdBy === creator && view.conversationId === conversationId, 'groups');
    remaining.push(expectedRoster(view, member.from));
  }
  return remaining;
}

async function ended(lab, index, phase, remaining) {
  const conversationId = lab.groups[index];
  const original = lab.admissions[index];
  const state = async () => {
    const { items } = await lab.member.call('conversations.members.leave.status', { conversationId });
    assert.equal(items.length, 1);
    assert.equal(items[0].joinId, original.joinId);
    if (!['left', 'removed'].includes(items[0].phase)) return false;
    assert.ok(admissionStatus(items[0], original, phase));
    if (lab.sender) {
      const roster = await lab.sender.call('conversations.get', { conversationId });
      verifyRoster(roster, conversationId, lab.creator, remaining[index]);
    }
    return true;
  };
  return until(state, Boolean, 90000);
}

async function searchAfterExit(page, post, phase) {
  await button(bar(page), '搜索').click();
  const search = page.getByRole('searchbox', { name: '搜索对话', exact: true });
  await search.fill(post.message);
  await page.locator('[data-chat-search="empty"], [data-chat-search="ready"]').waitFor();
  assert.equal(await page.locator('[data-search-conversation-id="' + post.conversationId + '"]').count(), 0);
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url() === new URL('/daemon/request/feed.blocks.ref.resolve', page.url()).href &&
      r.request().method() === 'POST' && r.request().frame() === page.mainFrame() && r.request().postDataJSON()?.ref === post.ref),
    search.evaluate((input, value) => {
      const clipboardData = new DataTransfer();
      clipboardData.setData('text/plain', value);
      input.dispatchEvent(new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }));
    }, post.ref),
  ]);
  const result = await response.json();
  assert.ok(membershipRefusal(response.status(), result, 'feed.blocks.ref.resolve', post.conversationId, phase));
  await page.keyboard.press('Escape');
  assert.equal(await postCard(page, post).count(), 0);
}

async function inaccessible({ member, sender, session }, posts) {
  const { page } = session;
  const visible = await list(member);
  for (const [index, post] of posts.entries()) {
    const phase = index === 0 ? 'left' : 'removed';
    const { conversationId, blockId, ref, message } = post;
    await verifyDenial(() => history(member, conversationId), conversationId, phase);
    await verifyDenial(() => member.call('feed.blocks.get', { conversationId, blockId }), conversationId, phase);
    await verifyDenial(() => member.call('feed.blocks.ref.resolve', { ref }), conversationId, phase);
    assert.ok(!visible.some(matches(post)));
    await postCard(page, post).waitFor({ state: 'detached' });
    assert.ok(!(await feedPage(page).innerText()).includes(message));
    await searchAfterExit(page, post, phase);
    const reply = message + ' stale reply';
    await verifyDenial(() => member.call('conversations.post', {
      conversationId, replyTo: blockId, feedBlockId: blockId, message: reply, summary: reply,
      idempotencyKey: randomUUID(),
    }), conversationId, phase);
    if (sender) {
      const entries = await history(sender, conversationId);
      assert.equal(entries.filter(row => row.messageId === blockId && row.message === message).length, 1);
      assert.ok(!entries.some(row => row.message === reply));
    }
  }
  const recovered = await recover(member);
  await page.reload({ waitUntil: 'domcontentloaded' });
  await openList(page);
  await feedPage(page).waitFor();
  for (const post of posts) {
    assert.ok(!recovered.some(matches(post)));
    assert.ok(!(await list(member)).some(matches(post)));
    assert.ok(!(await feedPage(page).innerText()).includes(post.message));
    assert.equal(await postCard(page, post).count(), 0);
  }
}

await pairedProduct('F26.04', async lab => {
  const { member, sender, creator, groups, session, step, observe } = lab;
  const { posts, marker } = await publish(lab);
  const signal = marker + ' checked';
  if (sender) {
    requireLab(await until(() => located(member, posts), Boolean, 70000));
  } else {
    const received = await until(() => history(member, groups[1]),
      rows => rows.some(entry => entry.from === creator && entry.message === signal), 125000);
    requireLab(received.some(entry => entry.from === creator && entry.message === signal));
    requireLab(await until(() => recoveredPosts(member, posts), Boolean, 65000));
  }
  observe(member, marker);
  let ready = false;
  await step('action', async () => {
    await checkCards(session.page, posts);
    ready = true;
  });
  requireLab(ready);
  ready = false;
  await step('outcome', async () => {
    const rows = await recover(member);
    for (const post of posts) {
      const available = rows.filter(matches(post));
      assert.equal(available.length, 1);
      assert.equal(available[0].ref, post.ref);
      assert.equal(available[0].message, post.message);
      if (available[0].remoteOnly) {
        assert.equal(available[0].canReply, false);
        assert.equal(available[0].canUnpublish, false);
      }
    }
    if (sender) assert.ok(await located(member, posts));
    ready = true;
  });
  requireLab(ready);
  await step('recovery', async () => {
    const remaining = sender ? await beforeRemoval(lab) : null;
    if (sender) {
      await send(sender, groups[1], signal);
    } else {
      const { item } = await member.call('conversations.members.leave', await original(lab, 0));
      assert.ok(admissionStatus(item, lab.admissions[0], 'waiting'));
    }
    const left = await ended(lab, 0, 'left', remaining);
    if (sender) {
      requireLab(left);
      await original(lab, 1);
      const receipt = await sender.call('conversations.members.remove', {
        conversationId: groups[1], memberId: member.from, idempotencyKey: randomUUID(),
      });
      verifyReceipt(receipt, groups[1], remaining[1]);
    } else assert.ok(left);
    const removed = await ended(lab, 1, 'removed', remaining);
    if (sender) assert.ok(removed);
    else requireLab(removed);
    await inaccessible(lab, posts);
  });
});
