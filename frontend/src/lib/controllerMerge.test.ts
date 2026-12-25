import assert from 'node:assert/strict';
import { test } from 'node:test';
import { controllersToMergeAgainst, parsePrincipalLines } from './controllerMerge.ts';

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
