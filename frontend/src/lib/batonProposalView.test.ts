import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
// @ts-expect-error Svelte's internals carry no types: the test takes the very proxy `$state` wraps a value in.
import { proxy } from 'svelte/internal/client';
import { batonActionView, type BatonActionRecord } from './batonActionViews.ts';
import {
  actionIdOfParam,
  batonActionBlurb,
  batonActionKind,
  batonActionSummary,
  batonBakeWindowSeconds,
  batonPagePath,
  batonProposalPath,
  batonStanding,
  batonStandingLine,
  batonStatusClass,
  committeeStandingLine,
  comparisonLine,
  comparisonSettled,
} from './batonProposalView.ts';
import { parseJsonExact } from './jsonText.ts';

test('baton proposal paths keep the stand canister id', () => {
  assert.equal(
    batonProposalPath('upgrade-7ujn4-ui-abcdef12', '7b04v-aaaaa-aaaam-ajkkq-cai'),
    '/baton/proposal/upgrade-7ujn4-ui-abcdef12?id=7b04v-aaaaa-aaaam-ajkkq-cai',
  );
  assert.equal(batonPagePath('aaaaa-aa'), '/baton?id=aaaaa-aa');
  assert.equal(batonPagePath(''), '/baton');
});

test('upgrade summary names the canister and the module', () => {
  const action = {
    action_type: 'managed_upgrade',
    approval_path: 'governance',
    payload: {
      bake_window_seconds: 0,
      targets: [{
        canister_id: '7ujn4-uiaaa-aaaam-ajkja-cai',
        registry_namespace: 'wasm',
        registry_path: 'casals-backend@main.wasm.gz',
        wasm_hash: 'ab',
        expected_module_hash: 'cd',
        upgrade_memory_keep: false,
      }],
    },
  };
  assert.equal(batonActionKind(action), 'managed_upgrade');
  assert.equal(batonActionSummary(action), 'Upgrade 7ujn4-uiaaa-aaaam-ajkja-cai to casals-backend@main.wasm.gz');
  assert.match(batonActionBlurb(action), /sha256-pinned/);
  assert.equal(batonBakeWindowSeconds(action), 0);
  assert.equal(batonStatusClass('COMPLETE'), 'badge-ok');
});

test('bundle deploy is named from the namespace, not the approval path', () => {
  const action = {
    action_type: 'managed_asset_provision',
    approval_path: 'governance',
    payload: {
      targets: [
        { canister_id: 'website', bundle_namespace: 'frontend/website/main' },
        { canister_id: 'docs', bundle_namespace: 'frontend/docs/main', extra_files: [{ key: 'robots.txt', content_b64: 'eA==' }] },
      ],
    },
  };
  assert.equal(batonActionKind(action), 'managed_asset_provision');
  assert.equal(batonActionSummary(action), 'Deploy bundles to 2 canisters');
});

test('a record without action_type is named as the managed upgrade the Baton runs it as', () => {
  const action = { payload: { targets: [{ canister_id: 'website', bundle_namespace: 'frontend/website/main' }] } };
  assert.equal(batonActionKind(action), 'managed_upgrade');
  assert.match(batonActionSummary(action), /^Upgrade website/);
});

test('approving waits until both reads of Casals\' records have settled, and a failed one is said', () => {
  assert.equal(comparisonSettled('reading', 'read'), false);
  assert.equal(comparisonSettled('read', 'reading'), false);
  assert.equal(comparisonSettled('read', 'failed'), true);
  assert.equal(comparisonSettled('failed', 'failed'), true);
  assert.match(comparisonLine('reading', 'read'), /^Reading Casals' records/);
  assert.equal(comparisonLine('read', 'read'), '');
  assert.match(comparisonLine('failed', 'read'), /records of its canisters could not be read: this proposal is shown in full, but not compared/);
  assert.match(comparisonLine('failed', 'failed'), /its canisters and its catalog could not be read/);
  assert.match(comparisonLine('read', 'failed'), /records of its catalog could not be read/);
});

test('a proposal\'s URL opens the action it names, whatever characters its id holds', () => {
  for (const id of ['x-%41', '50%', 'a/b?c#d', 'release app@2', ' padded ', 'plain-1']) {
    const path = batonProposalPath(id, 'aaaaa-aa');
    const segment = path.slice('/baton/proposal/'.length, path.indexOf('?'));
    // SvelteKit decodes the path segment once before the page reads params.id.
    assert.equal(actionIdOfParam(decodeURIComponent(segment)), id);
  }
  assert.equal(actionIdOfParam(undefined), '');
});

test('the proposal page holds the Baton\'s reply raw: in $state, a proxy would round its numbers', () => {
  const reply = parseJsonExact('{"action_type":"controller_grant","payload":{"targets":[],"principal":"aaaaa-aa",'
    + '"revoke":false,"expires_at":1798151486869619181,"reason":"","approval_policy":{"threshold":1,"eligible":[],"required":[]}}}') as BatonActionRecord;
  const expires = (a: BatonActionRecord) => batonActionView(a).blocks.flatMap((b) => b.rows).find((r) => r.path === 'expires_at')?.value ?? '';
  assert.match(expires(reply), /\(1798151486869619181 ns\)/);
  assert.match(expires(proxy(reply)), /rounded: the exact digits were not kept/);
  const page = readFileSync(new URL('../routes/baton/proposal/[id]/+page.svelte', import.meta.url), 'utf8');
  assert.match(page, /let action = \$state\.raw<BatonActionRecord \| null>/);
});

test('a Baton page acts on a stand\'s release only when its canister is the stand\'s own Baton', () => {
  const rows = [
    { canister_id: 'baton-a', stand: 'app', wasm: 'orchestration-baton@2.3.0' },
    { canister_id: 'backend-a', stand: 'app', wasm: 'app-backend@2' },
    { canister_id: 'late-baton', stand: 'app', wasm: 'orchestration-baton@2.3.0' },
    { canister_id: 'lone', stand: 'solo', wasm: 'solo@1' },
  ];
  assert.deepEqual(batonStanding(rows, 'baton-a'), { stand: 'app', standBaton: 'baton-a', own: true });
  assert.equal(batonStandingLine(batonStanding(rows, 'baton-a'), 'baton-a'), '');
  for (const cid of ['backend-a', 'late-baton']) {
    const s = batonStanding(rows, cid);
    assert.equal(s.own, false);
    assert.match(batonStandingLine(s, cid), new RegExp(`^${cid} is in stand app, but the stand's Baton is baton-a`));
  }
  assert.match(batonStandingLine(batonStanding(rows, 'nobody'), 'nobody'), /^Casals does not record nobody as a stand's Baton/);
  assert.match(batonStandingLine(batonStanding(rows, 'lone'), 'lone'), /stand solo, which has no Baton/);
});

test('a committee page says when it was opened on a canister other than the orchestra\'s committee', () => {
  assert.equal(committeeStandingLine('', 'aaaaa-aa'), '');
  assert.equal(committeeStandingLine('aaaaa-aa', 'aaaaa-aa'), '');
  assert.equal(committeeStandingLine('aaaaa-aa', null), '');
  assert.match(committeeStandingLine('rrkah-fqaaa-aaaaa-aaaaq-cai', 'aaaaa-aa'),
    /^rrkah-fqaaa-aaaaa-aaaaq-cai is not this orchestra's platform committee \(aaaaa-aa\)/);
  assert.match(committeeStandingLine('rrkah-fqaaa-aaaaa-aaaaq-cai', ''), /^This orchestra has no platform committee/);
});
