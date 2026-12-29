import { expect, it } from 'vitest';
import { matchesPublication, samePublisher, visibleText } from './daily-checks.mjs';

const author = '发布人　甲';
const scope = '可见范围　项目协作群 的群成员';
const correct = (by, audience) => matchesPublication(by, audience, '甲', '项目协作群');

it('recognizes the current member and only the source group', () => {
  expect(correct(author, scope)).toBe(true);
  expect(correct('发布人：甲', '可见范围：项目协作群的群成员')).toBe(true);
});

it.each(['发布人：', '发布人　乙', '发布人　甲乙'])('rejects an incorrect publisher field %s', by => {
  expect(correct(by, scope)).toBe(false);
});

it.each(['可见范围　其他测试群 的群成员', '可见范围　除项目协作群外所有人', '可见范围　项目协作群 的群成员及访客'])(
  'rejects an incorrect audience field %s', audience => expect(correct(author, audience)).toBe(false),
);

const user = 'user:a';
const party = { kind: 'user', id: user };
const row = { from: user, author: user, publishedBy: user };
const post = { author: party, publishedBy: party };

it('requires both persisted identities to match the sender', () => {
  expect(samePublisher(row, post, user)).toBe(true);
  for (const key of ['from', 'author', 'publishedBy']) {
    expect(samePublisher({ ...row, [key]: 'user:b' }, post, user)).toBe(false);
  }
  for (const key of ['author', 'publishedBy']) {
    expect(samePublisher(row, { ...post, [key]: { ...party, id: 'user:b' } }, user)).toBe(false);
    expect(samePublisher(row, { ...post, [key]: { ...party, kind: 'agent' } }, user)).toBe(false);
  }
});

it.each([
  [1, true, '1', '1'],
  [1, false, '1', null],
  [2, true, '1', null],
  [0, false, '', null],
  [1, true, '11', '11'],
])('checks badge count %i and visibility %s before using text %s', async (count, visible, text, expected) => {
  const locator = {
    count: async () => count,
    isVisible: async () => visible,
    innerText: async () => text,
  };
  expect(await visibleText(locator)).toBe(expected);
});
