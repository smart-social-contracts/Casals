import assert from 'node:assert/strict';
import { test } from 'node:test';
import { controllersToMergeAgainst, listChange, LiveReads, parsePrincipalLines, setBoxText } from './controllerMerge.ts';

const A = ['aaaaa-aa', 'r7inp-6aaaa-aaaaa-aaabq-cai'];
const B = ['rrkah-fqaaa-aaaaa-aaaaq-cai'];

test('the Set box holds the selected canister\'s live list once it is read, or nothing', () => {
  assert.equal(setBoxText(A), 'aaaaa-aa\nr7inp-6aaaa-aaaaa-aaabq-cai');
  assert.equal(setBoxText([]), '');
  assert.equal(setBoxText(null), '');
});

test('a live list read for the canister selected before does not count once another is selected', () => {
  const reads = new LiveReads();
  const forA = reads.begin('canister-a');
  // The proposer picks canister B before A's read returns: A's answer must not reach B's box.
  const forB = reads.begin('canister-b');
  assert.equal(reads.counts(forA, 'canister-b'), false);
  assert.equal(reads.counts(forB, 'canister-b'), true);
  // B selected, then A again: B's late answer does not count for A, nor does the first read of A.
  const forA2 = reads.begin('canister-a');
  assert.equal(reads.counts(forB, 'canister-a'), false);
  assert.equal(reads.counts(forA, 'canister-a'), false);
  assert.equal(reads.counts(forA2, 'canister-a'), true);
  // A read whose canister is no longer the selected one does not count, even as the newest.
  assert.equal(reads.counts(forA2, 'canister-b'), false);
  reads.drop();
  assert.equal(reads.counts(forA2, 'canister-a'), false);
});

test('the review says what a list changes against the list read just now', () => {
  assert.deepEqual(listChange(A, [...B, 'aaaaa-aa']), { added: B, removed: ['r7inp-6aaaa-aaaaa-aaabq-cai'] });
  assert.deepEqual(listChange(A, A), { added: [], removed: [] });
});

test('an Add/Remove controllers proposal is merged against the live list, never a cached record', () => {
  const live = ['aaaaa-aa', 'r7inp-6aaaa-aaaaa-aaabq-cai'];
  assert.deepEqual(controllersToMergeAgainst(live, 'ryjl3-tyaaa-aaaaa-aaaba-cai'), live);
});

test('without a live list, only a pasted list is used, and neither is an error', () => {
  assert.deepEqual(controllersToMergeAgainst(null, 'aaaaa-aa\naaaaa-aa, rrkah-fqaaa-aaaaa-aaaaq-cai\n'), ['aaaaa-aa', 'rrkah-fqaaa-aaaaa-aaaaq-cai']);
  assert.throws(() => controllersToMergeAgainst(null, ''), /Could not read the canister's current controllers/);
  assert.throws(() => controllersToMergeAgainst([], '  '), /Paste them/);
  assert.deepEqual(parsePrincipalLines(''), []);
});
