import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { callRefusal, conductorRefusal, deployRefusal, isStandsOwn, standDeployRefusal, type RefusalContext } from './conductorRefusals.ts';
import { listActionReasons, listActionState, type ListRow } from './orchestraList.ts';

const ctx: RefusalContext = {
  isController: false,
  conductorId: 'rrkah-fqaaa-aaaaa-aaaaq-cai',
  storeId: 'ryjl3-tyaaa-aaaaa-aaaba-cai',
  frontendId: 'qoctq-giaaa-aaaaa-aaaea-cai',
  multisigId: 'r7inp-6aaaa-aaaaa-aaabq-cai',
};
const row = (name: string, canister_id: string, wasm: string, extra: Record<string, unknown> = {}) =>
  ({ name, canister_id, wasm, kind: 'backend' as const, ...extra });
const baton = row('app-baton', 'rkp4c-7iaaa-aaaaa-aaaca-cai', 'orchestration-baton@2.0.0');
const committee = row('governance', ctx.multisigId, '');
const app = row('app-backend', 'rno2w-sqaaa-aaaaa-aaacq-cai', 'app@1');
const adoptedBare = row('legacy', 'renrk-eyaaa-aaaaa-aaada-cai', '', { adopted: true });
const frontend = { ...row('app-frontend', 'rdmx6-jaaaa-aaaaa-aaadq-cai', 'certified-assets@1'), kind: 'frontend' as const };

describe('what the conductor refuses a caller who is not its controller', () => {
  it('calls and browsing on a Baton, a multisig, an adopted canister or one of its own canisters', () => {
    const registered = row('theirs', 'r7inp-6aaaa-aaaaa-aaabq-cbi', 'app@1', { adopted: true });
    const vouchedBare = { ...adoptedBare, vouched: true };
    for (const c of [baton, committee, row('store', ctx.storeId, ''), row('mgmt', 'aaaaa-aa', ''), registered, vouchedBare]) {
      assert.match(conductorRefusal('call', c, ctx) ?? '', /only a controller of the conductor may call it through the conductor/);
      assert.match(conductorRefusal('browse', c, ctx) ?? '', /may browse it through the conductor/);
    }
    assert.equal(conductorRefusal('call', app, ctx), null);
    assert.equal(conductorRefusal('browse', { ...registered, vouched: true }, ctx), null);
    assert.equal(conductorRefusal('call', vouchedBare, { ...ctx, isController: true }), null);
    assert.equal(callRefusal('__shell__', app, { ...ctx, isController: true }), '__ methods cannot be called here');
  });

  it('start, stop, snapshot, restore and installing code on a Baton or a multisig', () => {
    for (const act of ['start', 'stop', 'snapshot', 'restore'] as const) {
      assert.match(conductorRefusal(act, baton, ctx) ?? '', new RegExp(`may ${act} it here; anyone else goes through its proposals`));
    }
    assert.match(conductorRefusal('deploy', committee, ctx) ?? '', /may install code on it here/);
    assert.match(conductorRefusal('deploy', adoptedBare, ctx) ?? '', /is an adopted canister: only a controller of the conductor installs code on it/);
    assert.equal(conductorRefusal('stop', app, ctx), null);
    for (const act of ['start', 'stop', 'snapshot', 'restore'] as const) {
      for (const c of [adoptedBare, { ...adoptedBare, vouched: true }, row('theirs', 'r7inp-6aaaa-aaaaa-aaabq-cbi', 'app@1', { adopted: true })]) {
        assert.match(conductorRefusal(act, c, ctx) ?? '', new RegExp(`may ${act} it through the conductor`), `${act} ${c.name}`);
      }
    }
  });

  it('the conductor never acts on itself, for anyone', () => {
    const self = row('casals-backend', ctx.conductorId, 'casals-backend@1');
    assert.match(conductorRefusal('stop', self, { ...ctx, isController: true }) ?? '', /does not stop itself/);
  });

  it('content goes only onto a frontend that is its stand\'s own, or the page for an orchestra-wide deployer', () => {
    assert.equal(conductorRefusal('bundle', frontend, ctx), null);
    assert.match(conductorRefusal('bundle', app, { ...ctx, isController: true }) ?? '', /content goes onto a frontend/);
    assert.match(conductorRefusal('bundle', { ...frontend, adopted: true }, ctx) ?? '', /is not its stand's own/);
    assert.equal(conductorRefusal('bundle', { ...frontend, adopted: true, vouched: true }, ctx), null);
    const page = { ...frontend, canister_id: ctx.frontendId };
    assert.ok(conductorRefusal('bundle', page, ctx));
    assert.equal(conductorRefusal('bundle', page, { ...ctx, deploysOrchestraWide: true }), null);
    assert.equal(isStandsOwn(page, ctx), false);
    const store = { ...frontend, canister_id: ctx.storeId };
    for (const c of [ctx, { ...ctx, isController: true }]) {
      assert.match(conductorRefusal('bundle', store, c) ?? '', /is the orchestra's store/);
    }
  });

  it('only a controller of the conductor installs a Baton\'s or a multisig\'s code', () => {
    assert.match(deployRefusal('orchestration-baton@2.5.0', app, ctx) ?? '', /a Baton's or a multisig's code: only a controller/);
    assert.equal(deployRefusal('app@2', app, ctx), null);
    assert.equal(deployRefusal('orchestration-multisig@1', app, { ...ctx, isController: true }), null);
    assert.match(deployRefusal('app@2', baton, ctx) ?? '', /is a Baton or a multisig/);
  });

  it('a controller of the conductor is refused nothing but the conductor acting on itself and __ methods', () => {
    const c = { ...ctx, isController: true };
    for (const r of [baton, committee, adoptedBare]) {
      for (const act of ['call', 'browse', 'start', 'stop', 'snapshot', 'restore', 'deploy'] as const) assert.equal(conductorRefusal(act, r, c), null);
    }
  });

  it('a conductor that does not report adopted refuses only by wasm and id, as before', () => {
    assert.equal(conductorRefusal('deploy', row('legacy', 'renrk-eyaaa-aaaaa-aaada-cai', ''), ctx), null);
  });
});

describe('the toolbar', () => {
  const listRow = (canister: ReturnType<typeof row>) => ({ key: canister.name, canister: { ...canister, status: 'running', snapshot: 'x', tags: [] }, core: false } as unknown as ListRow);
  const actx = { isController: false, allows: () => true, refusal: (r: ListRow, act: Parameters<typeof conductorRefusal>[0]) => conductorRefusal(act, r.canister, ctx) };

  it('disables what the conductor would refuse on a selected row, and gives its reason', () => {
    const sel = [listRow(app), listRow(baton)];
    const state = listActionState(sel, actx);
    assert.equal(state.stop, false);
    assert.equal(state.snapshot, false);
    assert.match(listActionReasons(sel, actx).stop ?? '', /'app-baton' is a Baton or a multisig/);
    assert.equal(listActionState([listRow(app)], actx).stop, true);
  });
});

describe('deploying a wasm, before the conductor is asked', () => {
  const ctx2: RefusalContext = { isController: false, conductorId: 'rrkah-fqaaa-aaaaa-aaaaq-cai', storeId: 's', frontendId: 'f', multisigId: 'r7inp-6aaaa-aaaaa-aaabq-cai' };
  const app = { name: 'app-backend', canister_id: 'rno2w-sqaaa-aaaaa-aaacq-cai', wasm: 'app@1', kind: 'backend' as const };
  const baton = { name: 'app-baton', canister_id: 'rkp4c-7iaaa-aaaaa-aaaca-cai', wasm: 'orchestration-baton@2.0.0', kind: 'backend' as const };

  it('a stand deploy skips the Baton and refuses a Baton\'s code on the members', () => {
    assert.equal(standDeployRefusal('app@2', 'app', [app, baton], ctx2), null);
    assert.match(standDeployRefusal('orchestration-baton@2.1.0', 'app', [app, baton], ctx2) ?? '', /is a Baton's or a multisig's code: only a controller of the conductor installs it on 'app-backend'/);
    assert.equal(standDeployRefusal('orchestration-baton@2.1.0', 'app', [app, baton], { ...ctx2, isController: true }), null);
  });

  it('a stand with nothing the conductor upgrades says so', () => {
    assert.equal(standDeployRefusal('app@2', 'gov', [baton], ctx2), "stand 'gov' has no canister the conductor upgrades");
  });

  it('one canister: the canister rule first, then the code', () => {
    assert.match(deployRefusal('app@2', baton, ctx2) ?? '', /'app-baton' is a Baton or a multisig/);
    assert.match(deployRefusal('orchestration-multisig@1.0.0', app, ctx2) ?? '', /multisig's code/);
    assert.equal(deployRefusal('app@2', app, ctx2), null);
  });
});

describe('destroying a canister', () => {
  const ctx3: RefusalContext = { isController: false, conductorId: 'rrkah-fqaaa-aaaaa-aaaaq-cai', storeId: 'ryjl3-tyaaa-aaaaa-aaaba-cai', frontendId: 'f', multisigId: 'm' };
  const app = { name: 'app-backend', canister_id: 'rno2w-sqaaa-aaaaa-aaacq-cai', wasm: 'app@1', kind: 'backend' as const };

  it('the conductor never destroys itself; for anyone else, a stand\'s own canisters only', () => {
    const self = { ...app, name: 'casals-backend', canister_id: ctx3.conductorId };
    assert.match(conductorRefusal('destroy', self, { ...ctx3, isController: true }) ?? '', /does not destroy itself/);
    assert.equal(conductorRefusal('destroy', app, ctx3), null);
    assert.match(conductorRefusal('destroy', { ...app, adopted: true }, ctx3) ?? '', /is not its stand's own \(one of the conductor's, or one somebody registered\): only a controller of the conductor destroys it/);
    assert.match(conductorRefusal('destroy', { ...app, canister_id: ctx3.storeId }, ctx3) ?? '', /is not its stand's own/);
    assert.equal(conductorRefusal('destroy', { ...app, adopted: true }, { ...ctx3, isController: true }), null);
  });
});
