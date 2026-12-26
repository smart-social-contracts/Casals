import assert from 'node:assert/strict';
import { test } from 'node:test';
import { listText, safeSentence } from './activityText.ts';

test('a grant event names its permissions whatever shape they were stored in', () => {
  assert.equal(listText(['canister.deploy', 'stand.edit']), 'canister.deploy, stand.edit');
  assert.equal(listText({}), '{}');
  assert.equal(listText('canister.deploy'), 'canister.deploy');
  assert.equal(listText({ cut: '{"a":', bytes: 9000 }), '{"a":… (shortened; 9,000 bytes in full)');
  assert.equal(listText(undefined), '');
  assert.equal(listText([1, 2]), '[1,2]');
});

test('a sentence that throws falls back to the event text', () => {
  assert.equal(safeSentence(() => { throw new TypeError('x.join is not a function'); }, () => 'grant_set'), 'grant_set');
});
