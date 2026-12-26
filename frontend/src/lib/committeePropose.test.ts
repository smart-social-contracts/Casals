import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { confirmationFor, confirms, proposalBytes, proposeRefusal, whenItRuns } from './committeePropose.ts';

const p = (t: string) => ({ toText: () => t });
const ANON = '2vxsx-fae';

describe('what the committee refuses, said before sending', () => {
  it('a controller list that is empty or names the anonymous principal', () => {
    assert.match(proposeRefusal({ SetCanisterControllers: { canister_id: p('aaaaa-aa'), controllers: [] } }) ?? '', /^refusing to leave the canister without a controller/);
    assert.equal(proposeRefusal({ SetCanisterControllers: { canister_id: p('aaaaa-aa'), controllers: [p(ANON)] } }), 'the anonymous principal cannot be a controller');
    assert.equal(proposeRefusal({ UpdateBatonSettings: { baton_id: p('aaaaa-aa'), add_controllers: [p(ANON)], remove_controllers: [] } }), 'the anonymous principal cannot be a controller');
    assert.equal(proposeRefusal({ SetCanisterControllers: { canister_id: p('aaaaa-aa'), controllers: [p('rrkah-fqaaa-aaaaa-aaaaq-cai')] } }), null);
  });

  it('a commander without a capability, or with one the Baton cannot have', () => {
    assert.equal(proposeRefusal({ AddCommander: { baton_id: p('a'), commander: p('b'), capabilities: [] } }), 'a commander needs at least one capability');
    assert.equal(proposeRefusal({ AddCommander: { baton_id: p('a'), commander: p('b'), capabilities: ['propose:managed_upgrade', 'Root*'] } }), 'not a Baton capability: Root*');
    assert.equal(proposeRefusal({ AddCommander: { baton_id: p('a'), commander: p('b'), capabilities: ['propose:managed_upgrade'] } }), null);
  });

  it('a signer\'s twenty-first open proposal', () => {
    const ok = { RemoveCommander: { baton_id: p('a'), commander: p('b') } };
    assert.equal(proposeRefusal(ok, { openByMe: 19 }), null);
    assert.match(proposeRefusal(ok, { openByMe: 20 }) ?? '', /at most 20 open proposals/);
  });

  it('a proposal larger than the committee takes', () => {
    const big = { UpgradeBaton: { baton_id: p('a'), wasm_module: new Uint8Array(1_900_000), arg: new Uint8Array(6) } };
    assert.ok(proposalBytes(big) > 1_900_000);
    assert.match(proposeRefusal(big) ?? '', /use UpgradeCanister, which streams it from the store/);
    assert.equal(proposeRefusal({ UpgradeBaton: { baton_id: p('a'), wasm_module: new Uint8Array(1_000_000), arg: new Uint8Array(6) } }), null);
  });

  it('ApplySheet is no longer taken', () => {
    assert.match(proposeRefusal({ ApplySheet: { casals_backend: p('a'), plan_hash: 'x', confirm_destructive: false, max_items: 1n } }) ?? '', /no longer supported/);
  });
});

describe('what the proposer confirms before sending, and when sending runs it', () => {
  const names: Record<string, string> = { 'r7inp-6aaaa-aaaaa-aaabq-cai': 'realm_backend' };
  const nameOf = (id: string) => names[id] ?? '';

  it('a destroy action is confirmed by the name of what it destroys, a batch by its count', () => {
    assert.equal(confirmationFor({ DestroyStand: { casals_backend: p('aaaaa-aa'), stand: 'demo' } }, nameOf), 'demo');
    assert.equal(confirmationFor({ DestroyCanister: { casals_backend: p('aaaaa-aa'), canister_id: p('r7inp-6aaaa-aaaaa-aaabq-cai') } }, nameOf), 'realm_backend');
    assert.equal(confirmationFor({ DestroyCanister: { casals_backend: p('aaaaa-aa'), canister_id: p('rrkah-fqaaa-aaaaa-aaaaq-cai') } }, nameOf), 'rrkah-fqaaa-aaaaa-aaaaq-cai');
    assert.equal(confirmationFor({ DestroyCanisters: { casals_backend: p('aaaaa-aa'), canister_ids: [p('aaaaa-aa'), p('rrkah-fqaaa-aaaaa-aaaaq-cai')] } }, nameOf), 'destroy 2');
  });

  it('a change of who controls a canister or who signs is confirmed too; other actions are not asked', () => {
    assert.equal(confirmationFor({ SetCanisterControllers: { canister_id: p('r7inp-6aaaa-aaaaa-aaabq-cai'), controllers: [p('aaaaa-aa')] } }, nameOf), 'realm_backend');
    assert.equal(confirmationFor({ UpdateBatonSettings: { baton_id: p('rrkah-fqaaa-aaaaa-aaaaq-cai'), add_controllers: [], remove_controllers: [] } }), 'rrkah-fqaaa-aaaaa-aaaaq-cai');
    assert.equal(confirmationFor({ ManageSigners: { add: [], remove: [], new_threshold: [1n] } }), 'change signers');
    assert.equal(confirmationFor({ RemoveCommander: { baton_id: p('aaaaa-aa'), commander: p('aaaaa-aa') } }), null);
    assert.equal(confirmationFor({ UpgradeCanister: { canister_id: p('aaaaa-aa') } }), null);
  });

  it('only the exact text confirms, and an action that needs none goes on', () => {
    assert.equal(confirms(' demo ', 'demo'), true);
    assert.equal(confirms('dem', 'demo'), false);
    assert.equal(confirms('', 'destroy 2'), false);
    assert.equal(confirms('DEMO', 'demo'), false);
    assert.equal(confirms('', null), true);
  });

  it('says that sending runs the action at once at a threshold of one, and when it is not known', () => {
    assert.match(whenItRuns(1), /sending runs this at once/);
    assert.match(whenItRuns(0), /sending runs this at once/);
    assert.match(whenItRuns(null), /could not be read: if it needs one approval, sending runs this at once/);
    assert.match(whenItRuns(3), /needs 3 approvals\. Yours comes with the proposal; it runs when 2 more signers approve\.$/);
    assert.match(whenItRuns(2), /it runs when 1 more signer approves\.$/);
  });
});
