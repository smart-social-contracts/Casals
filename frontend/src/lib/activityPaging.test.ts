import assert from 'node:assert/strict';
import { test } from 'node:test';
import { olderCursor, withOlder } from './activityPaging.ts';

test('reading on starts before the oldest event shown', () => {
  assert.equal(olderCursor([{ idx: 90 }, { idx: 88 }, { idx: 95 }]), 88);
  assert.equal(olderCursor([]), null);
});

test('older events are added after the newer ones, each once', () => {
  assert.deepEqual(withOlder([{ idx: 10 }, { idx: 9 }], [{ idx: 9 }, { idx: 8 }, { idx: 7 }]).map((e) => e.idx), [10, 9, 8, 7]);
});
