import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { proposalBytes, proposeRefusal } from './committeePropose.ts';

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
