import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  actionKind,
  actionSummary,
  committeePagePath,
  eventsForProposal,
  isRestrictedRead,
  isSignInRequired,
  proposalPagePath,
} from './multisigProposalView.ts';
import { multisigActionView } from './multisigActionViews.ts';

const EMPTY_CANDID = new Uint8Array([0x44, 0x49, 0x44, 0x4c, 0x00, 0x00]);

test('proposal paths keep an explicit committee canister id', () => {
  assert.equal(proposalPagePath(12n), '/multisig/proposal/12');
  assert.equal(proposalPagePath('4', 'aaaaa-aa'), '/multisig/proposal/4?id=aaaaa-aa');
  assert.equal(committeePagePath(''), '/multisig');
  assert.equal(committeePagePath('aaaaa-aa'), '/multisig?id=aaaaa-aa');
});

test('refused reads are told apart from real failures', () => {
  // The text an agent error carries when the committee refuses a non-signer.
  const refused = new Error(
    `Call failed: Method: list_proposals (query) "Message": "Canister called \`ic0.trap\` with message: 'unauthorized: proposals and events are readable by signers and controllers only'"`,
  );
  const signIn = new Error('unauthorized: sign in first');
  const broken = new Error('Failed to fetch');
  assert.deepEqual([refused, signIn, broken].map(isRestrictedRead), [true, false, false]);
  assert.deepEqual([refused, signIn, broken].map(isSignInRequired), [false, true, false]);
});

test('upgrade action summary names the canister and the module', () => {
  const sha = Uint8Array.from({ length: 32 }, (_, i) => i);
  const action = {
    UpgradeCanister: {
      canister_id: 'uyxn4-aaaaa-aaaaa-aaaaa-cai',
      store: 'ryjl3-tyaaa-aaaaa-aaaba-cai',
      key: 'wasm/casals-backend@main.wasm.gz',
      sha256: sha,
      arg: EMPTY_CANDID,
      wasm_memory_keep: false,
    },
  };
  assert.equal(actionKind(action), 'UpgradeCanister');
  assert.equal(actionSummary(action), 'Upgrade uyxn4-aaaaa-aaaaa-aaaaa-cai to casals-backend@main.wasm.gz');
  const rows = multisigActionView(action).blocks[0].rows;
  const by = (path: string) => rows.find((r) => r.path === path)?.value;
  assert.equal(by('key'), 'wasm/casals-backend@main.wasm.gz');
  assert.equal(by('sha256'), [...sha].map((b) => b.toString(16).padStart(2, '0')).join(''));
  assert.match(by('arg') ?? '', /empty argument/);
  assert.equal(by('wasm_memory_keep'), 'no');
});

test('manage signers shows every field, empty lists and an unchanged threshold included', () => {
  const action = { ManageSigners: { add: ['rd4en-signer'], remove: [], new_threshold: [] } };
  assert.equal(actionSummary(action), 'Manage signers');
  assert.deepEqual(multisigActionView(action).blocks[0].rows.map((r) => [r.label, r.value]), [
    ['Add signers', 'rd4en-signer'], ['Remove signers', '(none)'], ['New threshold', 'unchanged'],
  ]);
});

test('a deploy-bundle call to the conductor is described as a frontend publish', () => {
  const conductor = 'rrkah-fqaaa-aaaaa-aaaaq-cai';
  const action = {
    CallCanister: {
      canister: conductor,
      method: 'content_deploy',
      arg_json: JSON.stringify({ canister: 'website', namespace: 'frontend/website/main', bundle_sha256: 'abc123' }),
    },
  };
  assert.match(actionSummary(action, { conductorId: conductor }), /^Deploy frontend bundle → website from frontend\/website\/main/);
  assert.match(actionSummary(action), /^Call content_deploy on rrkah-/);
  const rows = multisigActionView(action, { conductorId: conductor }).blocks[0].rows;
  assert.equal(rows.find((r) => r.label === 'Frontend')?.value, 'website');
  assert.equal(rows.find((r) => r.label === 'Bundle')?.value, 'frontend/website/main');
  assert.equal(rows.find((r) => r.label === 'Bundle sha256')?.value, 'abc123');
});

test('eventsForProposal keeps the trail for one id, oldest first', () => {
  const events = [
    { at: 3n, kind: 'executed', detail: 'proposal 5' },
    { at: 1n, kind: 'proposed', detail: '5' },
    { at: 2n, kind: 'approved', detail: '4' },
    { at: 2n, kind: 'approved', detail: '5' },
    { at: 9n, kind: 'execute_failed', detail: 'install rejected' },
  ];
  const trail = eventsForProposal(events, 5n);
  assert.deepEqual(trail.map((e) => e.kind), ['proposed', 'approved', 'executed']);
});
