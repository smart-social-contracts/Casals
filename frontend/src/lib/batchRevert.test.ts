import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { CanisterSnapshots } from './api.ts';
import { revertLines, revertPlan } from './batchRevert.ts';

const listing = (canister: string, ids: string[], via: 'conductor' | 'baton' = 'conductor'): CanisterSnapshots => ({
  canister, canister_id: `${canister}-id`, keep: 2, via,
  snapshots: ids.map((id, i) => ({ id, taken_at: (i + 1) * 1e9, size: 1, label: i ? '' : 'before app@2', action_id: null, restores: [] })),
});

test('each selected canister is reverted to the snapshot the conductor lists now, with its id and time', () => {
  const plan = revertPlan(
    [{ name: 'a', snapshot: 's1' }, { name: 'b', snapshot: 'gone' }, { name: 'c', snapshot: 's9' }, { name: 'd', snapshot: 's1' }],
    { a: listing('a', ['s1', 's2']), b: listing('b', ['s3']), c: listing('c', ['s9'], 'baton'), d: new Error('no access') },
  );
  assert.deepEqual(plan.go, [{ canister: 'a', snapshot_id: 's1', taken_at: 1e9, label: 'before app@2' }]);
  assert.deepEqual(plan.skip.map((s) => s.canister), ['b', 'c', 'd']);
  assert.deepEqual(revertLines(plan, (ns) => `t${ns / 1e9}`), [
    'a: snapshot s1 from t1 (before app@2)',
    'b: not reverted, the snapshot the list shows is no longer there',
    'c: not reverted, its baton reverts it: use Revert on one of its snapshots',
    'd: not reverted, its snapshots could not be read: no access',
  ]);
});

test('a canister with no snapshot taken through Casals is not reverted', () => {
  assert.equal(revertPlan([{ name: 'a', snapshot: '' }], { a: listing('a', ['s1']) }).go.length, 0);
});
