import { test } from 'node:test';
import assert from 'node:assert/strict';
import { versionOptions } from './createCanisterForm.ts';
import type { Wasm } from './api';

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
