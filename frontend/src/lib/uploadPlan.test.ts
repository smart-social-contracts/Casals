import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { UploadItem } from './api.ts';
import { compare, matchRecord, nameOf, problems, targetOf, totalSecondsLeft, type PickedBundle, type PickedWasm } from './uploadPlan.ts';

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
