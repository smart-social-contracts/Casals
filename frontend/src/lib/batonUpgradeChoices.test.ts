import assert from 'node:assert/strict';
import { test } from 'node:test';
import { bakeWindowToSend, canisterIdsOffered, noModuleRecorded, startingUpgradeKey, upgradeFormStart, upgradeOptions } from './batonUpgradeChoices.ts';

const catalog = [
  { key: 'app-backend@1' },
  { key: 'app-backend@2' },
  { key: 'other-backend@5' },
  { key: 'zebra-thing@1' },
];

test('a canister is offered its own family\'s modules, never the whole catalog', () => {
  assert.deepEqual(upgradeOptions({ wasm: 'app-backend@1' }, catalog).map((w) => w.key), ['app-backend@1', 'app-backend@2']);
  // A family the catalog has no row of: nothing, rather than the alphabetically first module of another family.
  assert.deepEqual(upgradeOptions({ wasm: 'mystery@3' }, catalog), []);
});

test('a canister Casals records no module for is offered every module, and starts on none', () => {
  for (const wasm of ['', '  ']) {
    assert.equal(noModuleRecorded({ wasm }), true);
    assert.deepEqual(upgradeOptions({ wasm }, catalog).map((w) => w.key), catalog.map((w) => w.key));
    assert.equal(startingUpgradeKey({ wasm }, catalog), '');
  }
  assert.equal(noModuleRecorded({ wasm: 'app-backend@1' }), false);
});

test('a selected canister starts on the module it runs, when offered, else on none', () => {
  assert.equal(startingUpgradeKey({ wasm: 'app-backend@1' }, catalog), 'app-backend@1');
  assert.equal(startingUpgradeKey({ wasm: 'app-backend@9' }, catalog), '');
  assert.equal(startingUpgradeKey({ wasm: 'mystery@3' }, catalog), '');
});

test('a new proposal starts with nothing selected, approved or run, and the Baton\'s own bake window', () => {
  assert.deepEqual(upgradeFormStart(), { selected: {}, autoApprove: false, runPipeline: false, bakeWindow: '' });
});

test('the bake window is sent only when one is typed, as whole seconds', () => {
  assert.equal(bakeWindowToSend(''), undefined);
  assert.equal(bakeWindowToSend('  '), undefined);
  assert.equal(bakeWindowToSend(null), undefined);
  assert.equal(bakeWindowToSend(undefined), undefined);
  assert.equal(bakeWindowToSend('0'), 0);
  assert.equal(bakeWindowToSend(60), 60);
  for (const bad of ['-1', '1.5', 'x', '1e3']) assert.throws(() => bakeWindowToSend(bad), /whole number of seconds/, bad);
});

test('"apply to all" sets a module only on the selected canisters it is offered for', () => {
  const selected = [
    { canister_id: 'a', wasm: 'app-backend@1' },
    { canister_id: 'b', wasm: 'other-backend@5' },
    { canister_id: 'c', wasm: 'app-backend@2' },
  ];
  assert.deepEqual(canisterIdsOffered(selected, catalog, 'app-backend@2'), ['a', 'c']);
  assert.deepEqual(canisterIdsOffered(selected, catalog, 'zebra-thing@1'), []);
});
