import assert from 'node:assert/strict';
import { test } from 'node:test';
import { aliasLabel, aliasRows, filterAliasRows, sortAliasRows } from './aliasRows.ts';

const stored = { 'aaaaa-aa': 'Zed', 'r7inp-6aaaa-aaaaa-aaabq-cai': { nested: 1 }, 'ryjl3-tyaaa-aaaaa-aaaba-cai': 42, 'rrkah-fqaaa-aaaaa-aaaaq-cai': 'al\u202eice' };

test('aliases whose name is not text sort and show as raw JSON, marked, instead of breaking the page', () => {
  const rows = sortAliasRows(aliasRows(stored));
  assert.deepEqual(rows.map((r) => [r.name, r.rawName]), [['{"nested":1}', true], ['42', true], ['al\\u{202e}ice', false], ['Zed', false]]);
});

test('such an alias can still be found and removed by its principal', () => {
  const rows = aliasRows(stored);
  assert.deepEqual(filterAliasRows(rows, 'nested').map((r) => r.principal), ['r7inp-6aaaa-aaaaa-aaabq-cai']);
  assert.equal(filterAliasRows(rows, 'ryjl3').length, 1);
});

test('a canister gets an alias label only from a text name', () => {
  assert.equal(aliasLabel(stored, 'aaaaa-aa'), 'Zed');
  assert.equal(aliasLabel(stored, 'r7inp-6aaaa-aaaaa-aaabq-cai'), '');
  assert.equal(aliasLabel(undefined, 'x'), '');
});
