import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { test } from 'node:test';
import {
  DEPLOY_CONTENT_METHOD,
  contentByCanister,
  defaultNamespaceFor,
  deployBundleArgJson,
  isBusy,
  knownContentNamespaces,
  namespaceOk,
  propsHash,
  runCopy,
  SILENT_MS,
} from './contentDeploy.ts';
import type { ContentDeploy } from './api.ts';
import { Refused } from './callError.ts';

const canisters = [
  { name: 'website', content: 'frontend/website/main' },
  { name: 'casals-frontend', content: 'frontend/casals-ui/main' },
  { name: 'motoko-backend', content: '' },
];

test('contentByCanister maps frontends to their namespace', () => {
  const m = contentByCanister(canisters);
  assert.equal(m.get('website'), 'frontend/website/main');
  assert.equal(m.get('casals-frontend'), 'frontend/casals-ui/main');
  assert.equal(m.has('motoko-backend'), false);
  assert.equal(contentByCanister([]).size, 0);
});

test('defaultNamespaceFor and knownContentNamespaces', () => {
  assert.equal(defaultNamespaceFor(canisters, 'casals-frontend'), 'frontend/casals-ui/main');
  assert.equal(defaultNamespaceFor(canisters, 'motoko-backend'), '');
  assert.deepEqual(knownContentNamespaces(canisters), ['frontend/casals-ui/main', 'frontend/website/main']);
  assert.deepEqual(knownContentNamespaces([]), []);
});

test('namespaceOk mirrors the upload dialog rule', () => {
  assert.equal(namespaceOk('frontend/app/main'), true);
  assert.equal(namespaceOk('wasm/x'), false);
  assert.equal(namespaceOk('wasm'), false);
  assert.equal(namespaceOk('/leading'), false);
  assert.equal(namespaceOk('a/../b'), false);
  assert.equal(namespaceOk('has space'), false);
  assert.equal(namespaceOk(''), false);
});

test('deployBundleArgJson is the exact content_deploy payload; the hash is optional and lower-cased', () => {
  assert.equal(
    deployBundleArgJson({ canister: ' web ', namespace: 'frontend/x/main ', bundle_sha256: 'AB' + 'cd'.repeat(31) }),
    JSON.stringify({ canister: 'web', namespace: 'frontend/x/main', bundle_sha256: 'ab' + 'cd'.repeat(31) }),
  );
  assert.equal(deployBundleArgJson({ canister: 'web', namespace: 'ns' }), JSON.stringify({ canister: 'web', namespace: 'ns' }));
  assert.equal(deployBundleArgJson({ canister: 'web', namespace: 'ns', props_sha256: 'EF' }), '{"canister":"web","namespace":"ns","props_sha256":"ef"}');
});

test("propsHash is the hash of the namespace's asset properties, or of nothing", () => {
  const none = createHash('sha256').digest('hex');
  assert.equal(propsHash({ '/ui/1/.casals-assets.json': 'ab', '/ui/2/index.html': 'cd' }, ' ui/1/'), 'ab');
  assert.equal(propsHash({ '/ui/1/.casals-assets.json': 'ab', '/ui/2/index.html': 'cd' }, 'ui/2'), none);
});

const EXPIRED = new Error('Caught exception while attempting to read state: Server returned an error:\n  Code: 400 ()\n' +
  '  Body: Invalid request expiry: Specified ingress_expiry not within expected range');
const rec = (status: ContentDeploy['status'], at: number, remaining: number | null = 0, error = ''): ContentDeploy =>
  ({ canister: 'web', status, remaining, error, at });
type Answer = ContentDeploy | Error | null;

/** A copy whose call ends as `sent` and whose conductor shows `answers`, one per question, 1.5 s apart; the last repeats. */
async function copy(before: ContentDeploy | null, sent: ContentDeploy | Error, answers: Answer[], questions = Infinity) {
  const log: string[] = [];
  let [clock, asked] = [0, -1];
  const end = await runCopy('web', {
    send: async () => {
      if (sent instanceof Error) throw sent;
      return sent;
    },
    ask: async () => {
      const got = asked < 0 ? before : answers[Math.min(asked, answers.length - 1)];
      asked += 1;
      if (got instanceof Error) throw got;
      return got ? [{ ...rec('done', 1), canister: 'other' }, got] : [];
    },
    pause: async () => ((clock += 1500), asked < questions),
    onlost: () => log.push('lost'),
    onnews: (r) => log.push(String(r.remaining)),
    now: () => clock,
  });
  return { end, log, clock };
}

test('a copy the call answers for is followed to its end', async () => {
  assert.deepEqual(await copy(null, rec('done', 9), []), { end: { status: 'done', error: '' }, log: [], clock: 0 });
  const { end, log } = await copy(rec('done', 5), rec('running', 9, 50), [rec('done', 5), rec('running', 10, 25), rec('done', 11)]);
  assert.deepEqual([end, log], [{ status: 'done', error: '' }, ['50', '25']]);
});

test('a call that timed out: the copy goes on, and ends as the conductor says', async () => {
  for (const before of [null, rec('done', 5), rec('failed', 5, 0, 'old')]) {
    const running = [rec('running', 9, null), new Error('offline'), rec('running', 10, 25)];
    const done = await copy(before, EXPIRED, [...running, rec('done', 11)]);
    assert.deepEqual([done.end, done.log], [{ status: 'done', error: '' }, ['lost', 'null', '25']]);
    const failed = await copy(before, EXPIRED, [...running, rec('failed', 11, 0, 'the store changed')]);
    assert.deepEqual(failed.end, { status: 'failed', error: 'the store changed' });
  }
});

test('a conductor 0.8.1 shows the copy before until the first round has ended: that is not the end of this one', async () => {
  const old = rec('done', 5);
  const { end, log } = await copy(old, EXPIRED, [old, old, rec('running', 9, 95), rec('done', 10)]);
  assert.deepEqual([end, log], [{ status: 'done', error: '' }, ['lost', '95']]);
});

test('a conductor that says nothing of the copy: unknown, after as long as a first round may take', async () => {
  for (const before of [null, rec('done', 5)]) {
    const { end, clock } = await copy(before, EXPIRED, [before]);
    assert.equal(end?.status, 'unknown');
    assert.ok(clock > SILENT_MS && clock < SILENT_MS + 5000, String(clock));
  }
  const restarted = await copy(null, EXPIRED, [rec('running', 9, 25), null]);
  assert.deepEqual([restarted.end?.status, restarted.log], ['unknown', ['lost', '25']]);
});

test("another copy that ran before the call: its end is not this one's", async () => {
  const { end } = await copy(rec('running', 5, 25), EXPIRED, [rec('running', 6, 5), rec('done', 7)]);
  assert.equal(end?.status, 'unknown');
});

test('no answer from the conductor is no reason to give up; closing the window is', async () => {
  const { end, clock } = await copy(null, EXPIRED, [new Error('offline')], 2000);
  assert.equal(end, null);
  assert.ok(clock > 2 * SILENT_MS);
});

test('a refused or rejected call is a failure at once', async () => {
  const refused = new Refused("a content deploy of 'web' is already running");
  assert.deepEqual(await copy(null, refused, []), { end: { status: 'failed', error: refused.message }, log: [], clock: 0 });
  const rejected = new Error('Call was rejected:\n  Request ID: ab\n  Reject code: 5\n  Reject text: trapped\n');
  assert.equal((await copy(null, rejected, [])).end?.status, 'failed');
  await assert.rejects(copy(new Error('Not authenticated') as never, rec('done', 9), []), /Not authenticated/);
});

test('isBusy knows the refusals that say something still works on the canister', () => {
  assert.equal(isBusy("a content deploy of 'web' is already running"), true);
  assert.equal(isBusy("an upgrade of 'web' is still running"), true);
  assert.equal(isBusy("deployment 7 of 'web' is still running"), true);
  assert.equal(isBusy('store bundle web/v1 is 0123, expected 4567'), false);
});
