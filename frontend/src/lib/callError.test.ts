import { test } from 'node:test';
import assert from 'node:assert/strict';
import { callEnded, claimRefusal, readCallError, Refused } from './callError.ts';

// What the conductor returned when realm-backend 0.8.2 refused a canister it could not upgrade.
const REFUSED =
  "rolled back: call failed: Rejection code 5, Error from Canister 52jen-jl777-77775-aaafa-cai: Canister called `ic0.trap` with message: " +
  "'Upgrade refused, and nothing was changed: the realm keeps the release it runs and all of its data.'\n" +
  'Canister Backtrace:\nic_cdk::api::trap\ncanister_post_upgrade.command_export\n.\nConsider gracefully handling failures from this ' +
  'canister or altering the canister to handle exceptions. See documentation: https://docs.internetcomputer.org/references/execution-errors#trapped-explicitly';

test("a trap shows the canister's own words, and that the old version is back", () => {
  const e = readCallError(REFUSED);
  assert.equal(e.reason, 'Upgrade refused, and nothing was changed: the realm keeps the release it runs and all of its data.');
  assert.equal(e.rolledBack, true);
  assert.equal(e.detail, REFUSED);
});

test('a quote inside the message does not cut it short', () => {
  const e = readCallError("Canister called `ic0.trap` with message: 'the realm's data can't be read'\nCanister Backtrace:\nx");
  assert.equal(e.reason, "the realm's data can't be read");
  assert.equal(readCallError("Canister called `ic0.trap` with message: 'no 'a' here'. Consider gracefully handling").reason, "no 'a' here");
});

test('the install limit of the IC is said in words', () => {
  const raw = 'call failed: Rejection code 2, Canister 5iptu-f3777-77775-aaaga-cai is rate limited because it executed too many ' +
    'instructions in the previous install_code messages. Please retry installation after several minutes.';
  const e = readCallError(raw);
  assert.match(e.reason, /Wait several minutes, then try again/);
  assert.equal(e.detail, raw);
});

test('any other error is shown as it is', () => {
  assert.deepEqual(readCallError("unknown wasm 'realm-backend'"), {
    reason: "unknown wasm 'realm-backend'", rolledBack: false, detail: "unknown wasm 'realm-backend'" });
  assert.equal(readCallError('rolled back: api: module hash none, expected ab').reason, 'api: module hash none, expected ab');
  assert.equal(readCallError('').reason, 'Operation failed');
});

test('a canister or stand the caller cannot see is said so, without saying whether it exists', () => {
  assert.equal(readCallError("unknown canister 'app-vault'").reason, "Casals has no canister 'app-vault' that you can see.");
  assert.equal(readCallError("unknown stand 'tenant'").reason, "Casals has no stand 'tenant' that you can see.");
  assert.equal(readCallError("unknown wasm 'realm-backend'").reason, "unknown wasm 'realm-backend'");
});

test('an access code refused before the conductor answers is said in its words', () => {
  const refused = 'Call failed:\n  Method: grant_claim (update)\n  "Reject code": "4"\n  "Reject message": "Error from Canister ' +
    '52jen-jl777-77775-aaafa-cai: Canister rejected the message"';
  assert.equal(claimRefusal(new Error(refused)), 'invalid or already used access code');
  assert.equal(claimRefusal(new Refused('too many wrong access codes; try again later')), 'too many wrong access codes; try again later');
  assert.equal(claimRefusal('boom'), 'boom');
});

test('only an answer or a reject ends a call; a timeout or a lost connection does not', () => {
  assert.equal(callEnded(new Refused('unauthorized: needs canister.deploy')), true);
  assert.equal(callEnded(new Error('Call was rejected:\n  Request ID: ab\n  Reject code: 5\n  Reject text: x\n')), true);
  assert.equal(callEnded(new Error('Call failed:\n  Canister: x\n  Method: y (update)\n  "Reject code": "4"')), true);
  for (const lost of ['Request timed out after 300000 msec:\n  Request status: processing', 'TypeError: Failed to fetch',
    'Caught exception while attempting to read state: Body: Invalid request expiry']) {
    assert.equal(callEnded(new Error(lost)), false, lost);
  }
  assert.equal(callEnded('boom'), false);
});
