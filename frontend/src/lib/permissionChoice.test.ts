import assert from 'node:assert/strict';
import { test } from 'node:test';
import { PERMISSIONS } from './governanceUx.ts';
import {
  assignRefusal,
  assignScopeOf,
  choiceOf,
  choiceSummary,
  EVERYTHING_ADDS,
  grantChangedSince,
  noPermissions,
  permissionsToSend,
  toggleAllListed,
  toggleKey,
} from './permissionChoice.ts';

const catalog = PERMISSIONS.map((p) => p.key);

test('a new commander starts with nothing granted', () => {
  assert.deepEqual(permissionsToSend(noPermissions(), catalog), []);
  assert.equal(choiceSummary(noPermissions(), catalog), `0 of ${catalog.length} permissions`);
});

test('every listed permission ticked is sent as that list, never as *', () => {
  const all = toggleAllListed(noPermissions(), catalog);
  assert.deepEqual(permissionsToSend(all, catalog), catalog);
  assert.ok(!permissionsToSend(all, catalog).includes('*'));
  assert.deepEqual(permissionsToSend(toggleAllListed(all, catalog), catalog), []);
});

test('a grant that holds every listed key is saved again as that list', () => {
  assert.deepEqual(permissionsToSend(choiceOf([...catalog].reverse()), catalog), catalog);
});

test('* is sent only when it was chosen, and an existing * grant keeps it', () => {
  const star = choiceOf(['*']);
  assert.ok(star.everything);
  assert.deepEqual(permissionsToSend(star, catalog), ['*']);
  // Ticking a box leaves everything for the list.
  assert.deepEqual(permissionsToSend(toggleKey(star, 'canister.deploy'), catalog), ['canister.deploy']);
  assert.match(EVERYTHING_ADDS, /config calls reach other stands' own canisters/);
  assert.doesNotMatch(EVERYTHING_ADDS, /any canister/);
  assert.match(EVERYTHING_ADDS, /calls it does not hold/);
});

test('keys the page does not list are kept as the grant held them', () => {
  assert.deepEqual(permissionsToSend(choiceOf(['future.key', 'canister.deploy']), catalog), ['canister.deploy', 'future.key']);
});

test('?assign= names the orchestra, a section or a stand', () => {
  assert.deepEqual(assignScopeOf('orchestra'), { scope: 'orchestra', name: '' });
  assert.deepEqual(assignScopeOf('section:web'), { scope: 'section', name: 'web' });
  assert.deepEqual(assignScopeOf('stand:prod'), { scope: 'stand', name: 'prod' });
  assert.equal(assignScopeOf('*'), null);
  assert.equal(assignScopeOf(null), null);
});

test('an editor writes only when the grant is still what it opened', () => {
  const opened = { permissions: ['canister.deploy', 'stand.edit'], calls: [{ canister_id: 'c1', method: 'admin' }] };
  assert.equal(grantChangedSince(opened, { permissions: ['stand.edit', 'canister.deploy'], calls: [{ canister_id: 'c1', method: 'admin' }] }), null);
  assert.match(grantChangedSince(opened, { ...opened, permissions: ['stand.edit'] })!, /permissions changed/);
  assert.match(grantChangedSince(opened, { ...opened, calls: [] })!, /canister calls changed/);
  assert.match(grantChangedSince(opened, undefined)!, /removed/);
});

test('?assign= for a place that cannot be assigned opens nothing, and says why', () => {
  const sections = [{ name: 'web', stands: [{ name: 'prod' }] }, { name: 'Casals', stands: [{ name: 'core' }] }];
  const isCasals = (n: string) => n === 'Casals';
  assert.equal(assignRefusal({ scope: 'stand', name: 'prod' }, sections, isCasals), null);
  assert.equal(assignRefusal({ scope: 'orchestra', name: '' }, sections, isCasals), null);
  assert.match(assignRefusal({ scope: 'section', name: 'gone' }, sections, isCasals)!, /not in this orchestra/);
  assert.match(assignRefusal({ scope: 'stand', name: 'core' }, sections, isCasals)!, /Casals' own/);
});
