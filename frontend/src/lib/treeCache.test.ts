import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  clearCachedTrees,
  orchestraOpenPlan,
  parseCachedTree,
  readCachedTree,
  writeCachedTree,
  type TreeCacheStorage,
} from './treeCache.ts';

function memoryStorage(): TreeCacheStorage & { calls: string[]; data: Map<string, string> } {
  const data = new Map<string, string>();
  const calls: string[] = [];
  return {
    calls,
    data,
    getItem(key: string) {
      calls.push(`get:${key}`);
      return data.get(key) ?? null;
    },
    setItem(key: string, value: string) {
      calls.push(`set:${key}`);
      data.set(key, value);
    },
    removeItem(key: string) {
      data.delete(key);
    },
    get length() {
      return data.size;
    },
    key(i: number) {
      return [...data.keys()][i] ?? null;
    },
  };
}

test('Orchestra paints a cached tree without waiting on a live orchestra_get', () => {
  const liveCalls: string[] = [];
  const getTree = () => {
    liveCalls.push('orchestra_get');
    return { sections: [{ name: 'LIVE' }] };
  };

  const cached = {
    sections: [
      {
        name: 'Alpha',
        stands: [{ name: 'System', canisters: [{ name: 'backend', canister_id: 'aaaaa-aa' }] }],
      },
    ],
  };
  const plan = orchestraOpenPlan(cached);

  // First paint uses the cached snapshot only — live orchestra_get is not on the critical path.
  assert.equal(plan.waitForLive, false);
  assert.equal(plan.tree?.sections[0] && (plan.tree.sections[0] as { name: string }).name, 'Alpha');
  assert.deepEqual(liveCalls, []);
  assert.equal(typeof getTree, 'function');

  // Background refresh is still scheduled.
  assert.equal(plan.fetchLive, true);
});

test('Refresh / first visit without a cache still fetches live orchestra_get', () => {
  const plan = orchestraOpenPlan(null);
  assert.equal(plan.tree, null);
  assert.equal(plan.waitForLive, true);
  assert.equal(plan.fetchLive, true);
});

test('browser cache round-trips a tree and ignores junk', () => {
  const storage = memoryStorage();
  const tree = { sections: [{ name: 'Beta', stands: [] }] };
  writeCachedTree('backend-id', 'alice', tree, storage);
  assert.deepEqual(readCachedTree('backend-id', 'alice', storage), tree);
  assert.equal(parseCachedTree('not-json'), null);
  assert.equal(parseCachedTree('{"sections":"nope"}'), null);
  assert.equal(readCachedTree('other-backend', 'alice', storage), null);
});

test('the cached tree keeps no contacts or email, and is the signed-in principal\'s own', () => {
  const storage = memoryStorage();
  const tree = { sections: [], orchestra: { name: 'o', email: 'alice@example.org', contacts: { 'bob-principal': 'bob@example.org' } } };
  writeCachedTree('backend-id', 'alice', tree, storage);
  const stored = [...storage.data.values()].join('');
  assert.doesNotMatch(stored, /example\.org/);
  assert.deepEqual((readCachedTree('backend-id', 'alice', storage) as { orchestra?: unknown }).orchestra, { name: 'o', contacts: {}, email: '' });
  assert.equal(readCachedTree('backend-id', 'bob', storage), null);
  assert.equal(readCachedTree('backend-id', '', storage), null);
  writeCachedTree('backend-id', '', tree, storage);
  assert.equal(storage.data.size, 1);
});

test('logout removes every cached tree, and a tree under the old key is dropped when read', () => {
  const storage = memoryStorage();
  storage.data.set('casals.orchestraView.backend-id', JSON.stringify({ sections: [], orchestra: { contacts: { x: 'y@z' } } }));
  storage.data.set('unrelated', '1');
  assert.equal(readCachedTree('backend-id', 'alice', storage), null);
  assert.equal(storage.data.has('casals.orchestraView.backend-id'), false);
  writeCachedTree('backend-id', 'alice', { sections: [] }, storage);
  writeCachedTree('other-backend', 'bob', { sections: [] }, storage);
  clearCachedTrees(storage);
  assert.deepEqual([...storage.data.keys()], ['unrelated']);
});
