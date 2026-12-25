import { test } from 'node:test';
import assert from 'node:assert/strict';
import { buildCreateCanisterPayload, multisigCommanderOptions, versionOptions } from './createCanisterForm.ts';
import type { OrchestraView, Wasm } from './api';

const catalog = ['realm-backend@0.8.0-rc3', 'realm-backend@0.8.0', 'realm-backend@0.8.2', 'realm-backend@0.7.0', 'ic-frontend@1.0.1']
  .map((key) => ({ key }) as Wasm);

test('every version offered is a whole catalog key, newest first', () => {
  const options = versionOptions('realm-backend', catalog);
  // The conductor finds a WASM by its exact key, so a bare family ("Latest") could never be deployed.
  assert.ok(options.every((o) => catalog.some((w) => w.key === o.value)));
  assert.deepEqual(options, [
    { value: 'realm-backend@0.8.2', label: 'v0.8.2 · latest' },
    { value: 'realm-backend@0.8.0', label: 'v0.8.0' },
    { value: 'realm-backend@0.8.0-rc3', label: 'v0.8.0-rc3' },
    { value: 'realm-backend@0.7.0', label: 'v0.7.0' },
  ]);
  assert.deepEqual(versionOptions('unknown', catalog), []);
});

// ── a new baton's top commander ─────────────────────────────────────────────

const GOV = 'r7inp-6aaaa-aaaaa-aaabq-cai';
const OWN = 'rdmx6-jaaaa-aaaaa-aaadq-cai';
const OTHER = 'qoctq-giaaa-aaaaa-aaaea-cai';
const row = (name: string, canister_id: string, stand: string, wasm: string) => ({ name, canister_id, stand, wasm });
const viewWith = (multisig_id: string) => ({
  orchestra: {
    multisig_id,
    canisters: [
      row('rogue-committee', OTHER, 'tenant', 'orchestration-multisig@1.0.0'),
      row('governance', GOV, 'casals', 'orchestration-multisig@1.0.0'),
      row('app-committee', OWN, 'app', 'orchestration-multisig@1.0.0'),
      row('app-backend', 'rno2w-sqaaa-aaaaa-aaacq-cai', 'app', 'app-backend@1'),
    ],
  },
}) as unknown as OrchestraView;

test('a new baton is offered the governance committee as its default, by id, and committees of its own stand only', () => {
  const opts = multisigCommanderOptions(viewWith(GOV), 'app');
  assert.deepEqual(opts.map((o) => [o.value, o.preselect]), [[GOV, true], [OWN, false]]);
  assert.ok(opts.every((o) => !o.value.startsWith('$')));
  assert.match(opts[1].label, new RegExp(`stand app \\(${OWN}\\)`));
});

test('without a governance committee nothing is offered as the default, and another stand\'s committee not at all', () => {
  const opts = multisigCommanderOptions(viewWith(''), 'app');
  assert.deepEqual(opts.map((o) => o.value), [OWN]);
  assert.equal(opts.some((o) => o.preselect), false);
  assert.equal(multisigCommanderOptions(viewWith(''), 'other-stand').length, 0);
});

test('the baton is installed naming a principal, never a name the conductor would look up later', () => {
  const catalog = [{ key: 'orchestration-baton@2.0.0', path: '/wasm/baton.wasm.gz', sha256: '', kind: 'backend', type: 'baton', memory_keep: '' }] as Wasm[];
  const ok = buildCreateCanisterPayload('app', { name: 'app-baton', wasm_key: 'orchestration-baton@2.0.0', top_commander: GOV }, catalog);
  assert.equal(ok.install_arg, `(record { top_commander = principal "${GOV}" })`);
  assert.throws(() => buildCreateCanisterPayload('app', { name: 'b', wasm_key: 'orchestration-baton@2.0.0', top_commander: '__custom__', top_commander_custom: '$canister:multisig' }, catalog), /must be a principal/);
  assert.throws(() => buildCreateCanisterPayload('app', { name: 'b', wasm_key: 'orchestration-baton@2.0.0', top_commander: '__custom__', top_commander_custom: 'r7inp-6aaaa-aaaaa-aaabq-caj' }, catalog), /must be a principal/);
});

test('a new baton\'s top commander is neither the anonymous principal nor the management canister', () => {
  const catalog = [{ key: 'orchestration-baton@2.0.0', path: '/wasm/baton.wasm.gz', sha256: '', kind: 'backend', type: 'baton', memory_keep: '' }] as Wasm[];
  const make = (top: string) => () => buildCreateCanisterPayload('app', { name: 'b', wasm_key: 'orchestration-baton@2.0.0', top_commander: '__custom__', top_commander_custom: top }, catalog);
  assert.throws(make('2vxsx-fae'), /cannot be the anonymous principal/);
  assert.throws(make('aaaaa-aa'), /cannot be the management canister/);
  assert.doesNotThrow(make(GOV));
});
