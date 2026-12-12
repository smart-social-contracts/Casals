import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { CanisterRow, SectionRow, Wasm } from '$lib/api';
import type { StoreFile } from '$lib/wasmStoreClient';
import { bundleUses, keysToErase, listArtifacts, matchesQuery, refOf, servedBundles, sortArtifacts, verCmp, wasmUses, type Artifact } from './artifacts.ts';

const wasm = (key: string, sha256 = key) => ({ key, sha256 }) as Wasm;
const canister = (name: string, c: Partial<CanisterRow>) => ({ name, wasm: '', wasm_hash: '', content: '', ...c }) as CanisterRow;
const section = (name: string, template: SectionRow['template']): SectionRow => ({ name, description: '', template });

test('a release is newer than its own pre-releases', () => {
  const versions = ['0.8.0-slim.2', '0.7.0-rc10', '0.8.0', '0.7.0', 'main', '0.7.0-rc2', '0.10.0'];
  assert.deepEqual(versions.sort((a, b) => verCmp(b, a)), ['0.10.0', '0.8.0', '0.8.0-slim.2', '0.7.0', '0.7.0-rc10', '0.7.0-rc2', 'main']);
  assert.equal(verCmp('1.0.0', '1.0'), 0);
});

test('a wasm is used by the canisters that run it and the templates that name it', () => {
  const catalog = [wasm('realm@1'), wasm('realm@2')];
  const canisters = [canister('a', { wasm: 'realm@1' }), canister('b', { wasm: 'other@1' })];
  const sections = [section('Realms', { canisters: [{ name: '{stand}-backend', wasm: 'realm@2' }] }), section('Platform', null)];
  assert.deepEqual(wasmUses(catalog[0], catalog, canisters, sections), [{ kind: 'canister', name: 'a' }]);
  assert.deepEqual(wasmUses(catalog[1], catalog, canisters, sections), [{ kind: 'template', name: 'Realms' }]);
});

test('the module hash only counts for a canister whose own row is gone', () => {
  const catalog = [wasm('a@1', 'same'), wasm('b@1', 'same')];
  assert.deepEqual(wasmUses(catalog[0], catalog, [canister('x', { wasm: 'b@1', wasm_hash: 'same' })], []), []);
  assert.deepEqual(wasmUses(catalog[0], catalog, [canister('x', { wasm: 'gone@1', wasm_hash: 'same' })], []), [{ kind: 'canister', name: 'x' }]);
});

test('the maintenance module counts as used by Casals', () => {
  const w = wasm('casals-maintenance@1.0.0');
  assert.deepEqual(wasmUses(w, [w], [], []), [{ kind: 'casals', name: 'Casals' }]);
});

test('a bundle is used by the canisters that serve it and the templates that name it', () => {
  const sections = [section('Realms', { canisters: [{ content: 'release/realm/0.7.0' }] })];
  assert.deepEqual(bundleUses('release/realm/0.7.0', [canister('web', { content: 'release/realm/0.7.0' })], sections),
    [{ kind: 'canister', name: 'web' }, { kind: 'template', name: 'Realms' }]);
  assert.deepEqual(bundleUses('release/realm/0.7.0-rc2', [], sections), []);
});

test('a frontend with no recorded content is matched by the files it serves', () => {
  const bundles = {
    'ui/1': { 'index.html': 'a', 'app.js': 'b', '.ic-assets.json5': 'c', '.casals-assets.json': 'd' },
    'ui/2': { 'index.html': 'a', 'app.js': 'changed' },
    'ui/main': { 'index.html': 'a', 'app.js': 'b' },
    'ui/config-only': { '.ic-assets.json5': 'c' },
  };
  const served = servedBundles({ 'index.html': 'a', 'app.js': 'b', 'version.txt': 'e' }, bundles);
  assert.deepEqual(served, ['ui/1', 'ui/main']);
  assert.deepEqual(bundleUses('ui/1', [canister('casals-frontend', {})], [], { 'casals-frontend': served }), [{ kind: 'canister', name: 'casals-frontend' }]);
});

const file = (key: string, size = 1, modified_ns = 1): StoreFile => ({ key, size, modified_ns, sha256: `sha ${key}`, content_type: '' });
const pin = (key: string, path = `/wasm/${key}.wasm.gz`) => ({ ...wasm(key), path }) as Wasm;

const state = {
  catalog: [pin('realm@0.8.0'), pin('realm@0.8.0-rc3'), pin('gone@1')],
  files: [
    file('/wasm/realm@0.8.0.wasm.gz', 50, 3), file('/wasm/realm@0.8.0-rc3.wasm.gz', 40, 2), file('/wasm/loose@2.wasm.gz', 10, 9),
    file('/release/realm/0.7.0/index.html', 5, 4), file('/release/realm/0.7.0/_app/x/y.js', 6, 5), file('/deep/one/two/three/index.html', 7),
  ],
  canisters: [canister('agora', { wasm: 'realm@0.8.0-rc3' }), canister('web', { content: 'deep/one/two/three' }), canister('late', { content: 'not/uploaded/yet' })],
  sections: [],
  hashes: { 'release/realm/0.7.0': 'abc123' },
};
const ids = (rows: Artifact[]) => rows.map(refOf);

test('WASMs and bundles make one list, with unauthorized and missing files marked', () => {
  const rows = Object.fromEntries(listArtifacts(state).map((a) => [a.id, a]));
  assert.deepEqual(Object.keys(rows).sort(), [
    'bundle:deep/one/two/three', 'bundle:not/uploaded/yet', 'bundle:release/realm/0.7.0',
    'file:/wasm/loose@2.wasm.gz', 'wasm:gone@1', 'wasm:realm@0.8.0', 'wasm:realm@0.8.0-rc3',
  ]);
  assert.equal(rows['file:/wasm/loose@2.wasm.gz'].status, 'unauthorized');
  assert.equal(rows['wasm:gone@1'].status, 'missing');
  assert.equal(rows['bundle:not/uploaded/yet'].status, 'missing');
  const b = rows['bundle:release/realm/0.7.0'];
  assert.deepEqual([b.name, b.version, b.bytes, b.keys.length, b.modifiedNs, b.sha256], ['release/realm', '0.7.0', 11, 2, 5, 'abc123']);
});

test('nothing is called missing before the store has been listed', () => {
  assert.deepEqual(listArtifacts({ ...state, files: null }).map((a) => a.status), ['ok', 'ok', 'ok']);
});

test('search matches every word against name, version, hash, type and users', () => {
  const find = (q: string) => ids(listArtifacts(state).filter((a) => matchesQuery(a, q))).sort();
  assert.deepEqual(find('realm 0.8.0-rc'), ['realm@0.8.0-rc3']);
  assert.deepEqual(find('AGORA'), ['realm@0.8.0-rc3']);
  assert.deepEqual(find('abc12'), ['release/realm/0.7.0']);
  assert.deepEqual(find('realm bundle'), ['release/realm/0.7.0']);
  assert.equal(find(' ').length, 7);
});

test('sorting by use puts what is in use first, then name, then the newest version', () => {
  const rows = listArtifacts(state);
  assert.deepEqual(ids(sortArtifacts(rows, 'use', true)), [
    'deep/one/two/three', 'not/uploaded/yet', 'realm@0.8.0-rc3', 'gone@1', 'loose@2', 'realm@0.8.0', 'release/realm/0.7.0',
  ]);
  assert.equal(ids(sortArtifacts(rows, 'uploaded', false))[0], 'loose@2');
  assert.deepEqual(ids(sortArtifacts(rows, 'size', false)).slice(0, 2), ['realm@0.8.0', 'realm@0.8.0-rc3']);
});

test('deleting keeps a file that another catalog row still points at', () => {
  const shared = { ...state, catalog: [...state.catalog, pin('alias@1', '/wasm/realm@0.8.0.wasm.gz')] };
  const row = (key: string) => listArtifacts(shared).find((a) => a.wasm?.key === key)!;
  assert.deepEqual(keysToErase([row('realm@0.8.0')], shared.catalog), []);
  assert.deepEqual(keysToErase([row('realm@0.8.0'), row('alias@1')], shared.catalog), ['/wasm/realm@0.8.0.wasm.gz']);
});
