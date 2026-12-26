import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { UploadItem } from './api.ts';
import { PROPERTIES_FILE } from './assetProperties.ts';
import { bundleHash, hashesOf } from './bundle.ts';
import { compare, matchRecord, nameOf, othersRefusal, problems, targetOf, totalSecondsLeft, withProperties, type PickedBundle, type PickedWasm } from './uploadPlan.ts';

const wasm = (family: string, version: string, sha256 = 'a'.repeat(64), size = 10): PickedWasm => ({
  kind: 'wasm', id: `${family}@${version}`, fileName: `${family}-v${version}.wasm.gz`, family, version,
  bytes: new Uint8Array(size), packedSize: 4, sha256, pin: true, canisterKind: 'backend', wasmType: '', memoryKeep: '',
});
const bundle = (namespace: string, files: Record<string, string>, hash = 'b'.repeat(64)): PickedBundle => ({
  kind: 'bundle', id: namespace || 'folder', fileName: 'dist', namespace, hash,
  files: Object.entries(files).map(([path, sha256]) => ({ path, sha256, bytes: new Uint8Array(3) })),
});

test('a WASM goes under /wasm/ with its version, and is pinned as family@version', () => {
  assert.equal(targetOf(wasm('realm-backend', '0.8.2')), '/wasm/realm-backend@0.8.2.wasm.gz');
  assert.equal(nameOf(wasm('realm-backend', '0.8.2')), 'realm-backend@0.8.2');
  assert.equal(targetOf(wasm('app', '')), '/wasm/app@main.wasm.gz');
});

test('the store says whether a WASM is new, the same, or replaces another file', () => {
  const w = wasm('app', '1');
  assert.deepEqual([compare(w, {}).status, compare(w, {}).bytes, compare(w, {}).pieces], ['new', 10, 1]);
  assert.deepEqual([compare(w, { [targetOf(w)]: w.sha256 }).status, compare(w, { [targetOf(w)]: w.sha256 }).bytes], ['same', 0]);
  assert.equal(compare(w, { [targetOf(w)]: 'c'.repeat(64) }).status, 'changes');
});

test('a bundle sends only its changed files and removes what left it', () => {
  const b = bundle('frontend/web/1', { 'index.html': 'h1', 'app.js': 'j2' });
  const store = { '/frontend/web/1/index.html': 'h1', '/frontend/web/1/app.js': 'j1', '/frontend/web/1/old.js': 'o', '/frontend/web/10/x': 'x' };
  const c = compare(b, store);
  assert.deepEqual([c.status, c.write, c.remove, c.unchanged, c.bytes, c.pieces], ['changes', ['app.js'], ['old.js'], 1, 3, 1]);
  assert.equal(compare(b, {}).status, 'new');
  assert.equal(compare(b, { '/frontend/web/1/index.html': 'h1', '/frontend/web/1/app.js': 'j2' }).status, 'same');
});

test('a list with a missing name, a bad namespace or two picks for one place cannot be sent', () => {
  const found = problems([wasm('', '1'), bundle('wasm/x', {}), wasm('app', '1'), { ...wasm('app', '1'), id: 'again', fileName: 'again.wasm' }]);
  assert.match(found['@1'], /family name/);
  assert.match(found['wasm/x'], /namespace/);
  assert.equal(found['app@1'], undefined);
  assert.match(found.again, /already goes to \/wasm\/app@1\.wasm\.gz/);
});

test('time left counts the pieces at the pace so far and each artifact left at its overhead', () => {
  const pace = { sentPieces: 4, sendMs: 4000, overheadMs: 0, finished: 0 };
  assert.equal(totalSecondsLeft(8, 2, pace), 8 + 12);
  assert.equal(totalSecondsLeft(8, 2, { ...pace, overheadMs: 8000, finished: 2 }), 8 + 8);
  assert.equal(totalSecondsLeft(8, 2, { ...pace, sendMs: 1000 }), null);
  assert.equal(totalSecondsLeft(0, 1, { sentPieces: 0, sendMs: 0, overheadMs: 0, finished: 0 }), 6);
  assert.equal(totalSecondsLeft(0, 0, pace), 0);
});

test('taking up a closed upload matches files by place and sha256, not by name alone', () => {
  const a = wasm('app', '1'), b = wasm('api', '2', 'c'.repeat(64));
  const items = [a, b].map((p) => ({ target: targetOf(p), sha256: p.sha256, state: 'waiting' }) as UploadItem);
  items.push({ ...items[0], state: 'done' });
  const otherBytes = { ...b, id: 'rebuilt', sha256: 'd'.repeat(64) };
  const m = matchRecord(items, [otherBytes, a]);
  assert.deepEqual(Object.keys(m.found), ['0']);
  assert.deepEqual(m.missing, [1]);
  assert.deepEqual(m.extra.map((p) => p.id), ['rebuilt']);
  assert.deepEqual(matchRecord(items, [{ ...a, id: 'again' }]).sent.map((p) => p.id), []);
  const doneOnly = [{ ...items[0], state: 'done' } as UploadItem];
  assert.deepEqual(matchRecord(doneOnly, [a]).sent.map((p) => p.id), ['app@1']);
});

// ── the asset properties file (.casals-assets.json) ────────────────────────

const file = (path: string, text: string) => ({ path, bytes: new TextEncoder().encode(text), sha256: '' });
const POLICY = '[{"match": "**/*", "security_policy": "standard"}]';

test('a picked bundle with a policy gets the properties file the CLI writes, outside its hash', async () => {
  const read = [file('index.html', '<p>'), file('.ic-assets.json5', POLICY)];
  const { files, properties, hash } = await withProperties(read);
  assert.deepEqual(files.map((f) => f.path), ['index.html', '.ic-assets.json5']);
  assert.equal(properties?.path, PROPERTIES_FILE);
  assert.match(new TextDecoder().decode(properties!.bytes), /"\/index.html": \{"allow_raw_access": null, "enable_aliasing": null, "headers": \{"Content-Security-Policy"/);
  assert.equal(hash, await bundleHash(hashesOf(files)));
});

test('a properties file the bundle brought is replaced when it has a policy, kept when it has none', async () => {
  const stale = file(PROPERTIES_FILE, '{"/index.html": {"headers": {"X": "stale"}}}');
  const withPolicy = await withProperties([file('index.html', '<p>'), file('.ic-assets.json5', POLICY), stale]);
  assert.doesNotMatch(new TextDecoder().decode(withPolicy.properties!.bytes), /stale/);
  assert.ok(!withPolicy.files.some((f) => f.path === PROPERTIES_FILE));
  const without = await withProperties([file('index.html', '<p>'), stale]);
  assert.equal(without.properties, stale);
  assert.equal((await withProperties([file('index.html', '<p>')])).properties, null);
});

test('a policy this page cannot resolve as the CLI does stops the pick and names the command line', async () => {
  await assert.rejects(
    withProperties([file('index.html', '<p>'), file('.ic-assets.json5', '[{"match": "**/*", "headers": {"X": 1.5}}]')]),
    /casals upgrade --content/,
  );
});

test('an upload writes the properties file and never removes it', () => {
  const ns = 'frontend/web/1';
  const props = { path: PROPERTIES_FILE, sha256: 'p2', bytes: new Uint8Array(5) };
  const b: PickedBundle = { ...bundle(ns, { 'index.html': 'h1' }), properties: props };
  const old = { '/frontend/web/1/index.html': 'h1', [`/frontend/web/1/${PROPERTIES_FILE}`]: 'p1' };
  const c = compare(b, old);
  assert.deepEqual([c.write, c.remove, c.properties, c.status], [[PROPERTIES_FILE], [], 'write', 'changes']);
  assert.equal(compare(b, { ...old, [`/frontend/web/1/${PROPERTIES_FILE}`]: 'p2' }).properties, 'same');
  // A bundle with no policy: the namespace keeps the one it has, and says so.
  const plain = compare(bundle(ns, { 'index.html': 'h1' }), old);
  assert.deepEqual([plain.remove, plain.properties, plain.status], [[], 'kept', 'same']);
  assert.equal(compare(bundle(ns, { 'index.html': 'h1' }), { '/frontend/web/1/index.html': 'h1' }).properties, 'none');
});

// ── other bundles under the namespace ───────────────────────────────────────

test('an upload to a parent namespace is refused rather than remove other bundles', () => {
  const b = bundle('frontend/casals-ui', { 'index.html': 'h1', 'app.js': 'j1' });
  const store = {
    '/frontend/casals-ui/0.8.0/index.html': 'a', '/frontend/casals-ui/0.8.0/app.js': 'b',
    '/frontend/casals-ui/0.8.1/index.html': 'c', '/frontend/casals-ui/0.8.1/_app/x.js': 'd',
    '/frontend/other/1/index.html': 'e',
  };
  const c = compare(b, store);
  assert.deepEqual(c.others, [
    { namespace: 'frontend/casals-ui/0.8.0', files: 2 },
    { namespace: 'frontend/casals-ui/0.8.1', files: 2 },
  ]);
  assert.match(othersRefusal(c)!, /frontend\/casals-ui\/0\.8\.0 \(2 files\), frontend\/casals-ui\/0\.8\.1 \(2 files\)/);
  // The top level holds every app: refused too.
  assert.equal(compare(bundle('frontend', { 'index.html': 'h' }), store).others!.length, 3);
});

test("a bundle's own folders, and a namespace of its own, are not refused", () => {
  const store = { '/frontend/web/1/index.html': 'h0', '/frontend/web/1/docs/index.html': 'd0', '/frontend/web/1/old.js': 'o' };
  const c = compare(bundle('frontend/web/1', { 'index.html': 'h1', 'docs/index.html': 'd1' }), store);
  assert.deepEqual([c.others, c.remove, othersRefusal(c)], [[], ['old.js'], null]);
  assert.deepEqual(compare(bundle('frontend/web/2', { 'index.html': 'h' }), store).others, []);
});
