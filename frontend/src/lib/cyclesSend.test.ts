import assert from 'node:assert/strict';
import { test } from 'node:test';
import { sendPlan, type SendInput } from './cyclesSend.ts';

const base: SendInput = {
  to: 'ryjl3-tyaaa-aaaaa-aaaba-cai', amount: null, all: false, validId: (id) => /^[a-z0-9-]+-cai$/.test(id),
  canisters: [{ name: 'app', canister_id: 'ryjl3-tyaaa-aaaaa-aaaba-cai' }], spendable: 5e12, format: (n) => `${n / 1e12} TC`,
};

test('a blank amount sends nothing: everything spendable is a choice of its own', () => {
  assert.deepEqual(sendPlan(base), { ok: false, error: 'Give an amount, or tick "everything spendable".' });
  const all = sendPlan({ ...base, all: true });
  assert.ok(all.ok && all.args.all === true && !('amount' in all.args));
  assert.match(all.ok ? all.review : '', /everything spendable \(5 TC when last read\) .* to app \(ryjl3-tyaaa-aaaaa-aaaba-cai\)/);
});

test('the review names the target and the amount', () => {
  const p = sendPlan({ ...base, amount: 1.5e12 });
  assert.ok(p.ok);
  assert.deepEqual(p.ok && p.args, { canister_id: 'ryjl3-tyaaa-aaaaa-aaaba-cai', amount: 1.5e12 });
  const outside = sendPlan({ ...base, amount: 1e12, to: 'aaaaa-aa-cai' });
  assert.match(outside.ok ? outside.review : '', /aaaaa-aa-cai, which is not a canister of this orchestra/);
});

test('a bad id, both choices, or no amount are refused', () => {
  assert.equal(sendPlan({ ...base, to: 'not an id', amount: 1 }).ok, false);
  assert.equal(sendPlan({ ...base, to: ' ', amount: 1 }).ok, false);
  assert.equal(sendPlan({ ...base, all: true, amount: 1 }).ok, false);
  assert.equal(sendPlan({ ...base, amount: 0 }).ok, false);
});
