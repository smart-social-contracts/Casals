import assert from 'node:assert/strict';
import { test } from 'node:test';
import { allowEvery, changed, clearSelection, draftFrom, savedMessage, selectListed, subnetsToSave, toggleSubnet, unlisted } from './subnetWhitelist.ts';

test('a whitelist is saved as it stands; clearing it saves nothing', () => {
  const d = draftFrom(['eu-1', 'eu-2'], ['eu-1', 'eu-2', 'us-1']);
  assert.deepEqual(subnetsToSave(d), ['eu-1', 'eu-2']);
  assert.equal(subnetsToSave(clearSelection()), null);
  assert.equal(changed(clearSelection(), ['eu-1']), true);
});

test('"no restriction" is sent only when chosen', () => {
  assert.deepEqual(subnetsToSave(allowEvery(['a'])), []);
  // Every listed subnet ticked is that list, not "no restriction".
  assert.deepEqual(subnetsToSave(selectListed(['a', 'b'])), ['a', 'b']);
  // After a failed read nothing is listed: an empty list of available subnets is not "allow all".
  assert.equal(subnetsToSave(selectListed([])), null);
  assert.equal(savedMessage([]), 'Saved: no whitelist, every subnet allowed');
});

test('a whitelisted subnet the dashboard did not list is kept', () => {
  const d = draftFrom(['eu-1', 'gone'], ['eu-1', 'us-1']);
  assert.deepEqual(unlisted(d, ['eu-1', 'us-1']), ['gone']);
  assert.deepEqual(subnetsToSave(toggleSubnet(d, 'us-1')), ['eu-1', 'gone', 'us-1']);
  assert.equal(changed(d, ['gone', 'eu-1']), false);
});

test('no stored whitelist opens as "allow all"; unticking one makes a list', () => {
  const d = draftFrom([], ['a', 'b', 'c']);
  assert.ok(d.allowAll);
  assert.deepEqual(subnetsToSave(toggleSubnet(d, 'b')), ['a', 'c']);
});
