import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import type { ApprovalView } from './approvalView.ts';
import { sha256Hex } from './sha256.ts';
import { multisigActionView, multisigSpecFields, type MultisigViewContext } from './multisigActionViews.ts';

// ── multisig.did and the client's IDL against the page's specs ─────────────

/** `Name : record { a : …; b : … }` per variant of `type BatonAction = variant { … }` in multisig.did. */
function didActions(): Record<string, string[]> {
  const did = readFileSync(new URL('../../../packages/orchestration/multisig/multisig.did', import.meta.url), 'utf8')
    .replace(/\/\/[^\n]*/g, '');
  const start = did.indexOf('type BatonAction = variant {');
  assert.ok(start >= 0, 'multisig.did has no BatonAction');
  let depth = 0;
  let end = start;
  for (let i = did.indexOf('{', start); i < did.length; i++) {
    if (did[i] === '{') depth++;
    if (did[i] === '}' && --depth === 0) { end = i; break; }
  }
  const body = did.slice(did.indexOf('{', start) + 1, end);
  const out: Record<string, string[]> = {};
  for (const m of body.matchAll(/(\w+)\s*:\s*record\s*\{([^}]*)\}/g)) {
    out[m[1]] = [...m[2].matchAll(/(\w+)\s*:/g)].map((f) => f[1]);
  }
  return out;
}

/** `Name: I.Record({ a: …, b: … })` per variant of the client's BatonAction IDL. */
function clientActions(): Record<string, string[]> {
  const src = readFileSync(new URL('./multisigClient.ts', import.meta.url), 'utf8');
  const start = src.indexOf('const BatonAction = I.Variant({');
  assert.ok(start >= 0, 'multisigClient.ts has no BatonAction IDL');
  const body = src.slice(start, src.indexOf('\n  });', start));
  const out: Record<string, string[]> = {};
  for (const m of body.matchAll(/(\w+): I\.Record\(\{([^}]*)\}\)/g)) {
    out[m[1]] = [...m[2].matchAll(/(\w+):/g)].map((f) => f[1]);
  }
  return out;
}

describe('every field of every committee action has a place on the page', () => {
  const did = didActions();
  const client = clientActions();
  const page = multisigSpecFields();

  it('found the actions', () => {
    assert.ok(Object.keys(did).length >= 13);
  });

  it('the client decodes every action and field multisig.did has (a field the IDL lacks is dropped unseen)', () => {
    assert.deepEqual(Object.keys(client).sort(), Object.keys(did).sort());
    for (const [kind, fields] of Object.entries(did)) assert.deepEqual([...client[kind]].sort(), [...fields].sort(), kind);
  });

  it('the page shows every action and field multisig.did has', () => {
    assert.deepEqual(Object.keys(page).sort(), Object.keys(did).sort());
    for (const [kind, fields] of Object.entries(did)) {
      const missing = fields.filter((f) => !page[kind].includes(f));
      assert.deepEqual(missing, [], `${kind}: show ${missing.join(', ')}`);
    }
  });
});

// ── what each finding needed the page to show ───────────────────────────────

const CONDUCTOR = 'rrkah-fqaaa-aaaaa-aaaaq-cai';
const STORE = 'ryjl3-tyaaa-aaaaa-aaaba-cai';
const FRONTEND = 'r7inp-6aaaa-aaaaa-aaabq-cai';
const SIGNER = '2eqns-rmzes-7npxw-dxpw2-qdy2s-mw6ix-svdo2-oya7o-a6ldc-sqgwh-bqe';
const p = (text: string) => ({ toText: () => text });
const SET_PERMISSIONS = Uint8Array.from(Buffer.from('4449444c066d686c0387a3f6be0300f7dfb9b90c00eae892d40c006e016c01a7e286dc0c026b02fcb88b840303b0ced18403036e0401050100010002011d9924bed7dec3bbeda80f1a932de45e551bb4ec03ee0796314a06b1c302010a0000000000000001010101011d9924bed7dec3bbeda80f1a932de45e551bb4ec03ee0796314a06b1c302', 'hex'));
const MODULE = new Uint8Array(4096).map((_, i) => i & 255);

const ctx: MultisigViewContext = {
  conductorId: CONDUCTOR,
  storeId: STORE,
  canisters: [{ canister_id: FRONTEND, name: 'casals-frontend', stand: 'casals', content: 'frontend/casals/1', controllers: [CONDUCTOR, SIGNER] }],
  wasms: [{ key: 'certified-assets@1.0.0', path: '/wasm/certified-assets.wasm.gz', sha256: 'ab'.repeat(32) }, { key: 'orchestration-baton@2', path: '/wasm/baton.wasm.gz', sha256: sha256Hex(MODULE) }],
};

const rows = (v: ApprovalView) => v.blocks.flatMap((b) => b.rows);
const at = (v: ApprovalView, path: string) => rows(v).filter((r) => r.path === path);

describe('UpgradeCanister', () => {
  const action = (over: Record<string, unknown> = {}) => ({
    UpgradeCanister: { canister_id: p(FRONTEND), store: p(STORE), key: 'wasm/certified-assets.wasm.gz', sha256: Uint8Array.from(Buffer.from('ab'.repeat(32), 'hex')), arg: SET_PERMISSIONS, wasm_memory_keep: false, ...over },
  });

  it('shows the install argument decoded, not only its size', () => {
    const v = multisigActionView(action(), ctx);
    const arg = at(v, 'arg');
    assert.match(arg[0].value, /set_permissions = opt record \{ prepare = vec \{\}; commit = vec \{ principal "2eqns-/);
    assert.equal(arg[0].tone, 'warn');
  });

  it('warns when the store is not Casals\' store', () => {
    const v = multisigActionView(action({ store: p(SIGNER) }), ctx);
    assert.equal(at(v, 'store')[0].tone, 'warn');
    assert.equal(at(multisigActionView(action(), ctx), 'store')[0].tone, undefined);
  });
});

describe('UpgradeBaton', () => {
  it('shows the module\'s sha256 and the catalog entry it matches', () => {
    const v = multisigActionView({ UpgradeBaton: { baton_id: p(FRONTEND), wasm_module: MODULE, arg: Uint8Array.from(Buffer.from('4449444c0000', 'hex')) } }, ctx);
    const mod = at(v, 'wasm_module');
    assert.equal(mod[0].value, sha256Hex(MODULE));
    assert.match(mod[1].value, /orchestration-baton@2/);
  });

  it('warns when the module matches no catalog entry', () => {
    const v = multisigActionView({ UpgradeBaton: { baton_id: p(FRONTEND), wasm_module: MODULE.slice(1), arg: [] } }, ctx);
    assert.equal(at(v, 'wasm_module')[1].tone, 'warn');
  });
});

describe('destroying canisters', () => {
  it('labels the principal as where the cycles go, and warns when it is not the conductor', () => {
    const v = multisigActionView({ DestroyCanisters: { canister_ids: [p(FRONTEND)], casals_backend: p(SIGNER) } }, ctx);
    const to = at(v, 'casals_backend')[0];
    assert.equal(to.label, 'Cycles go to');
    assert.equal(to.tone, 'warn');
    assert.equal(at(multisigActionView({ DestroyCanister: { canister_id: p(FRONTEND), casals_backend: p(CONDUCTOR) } }, ctx), 'casals_backend')[0].tone, undefined);
  });
});

describe('content_deploy through CallCanister', () => {
  const deploy = (arg: string, canister = CONDUCTOR) => multisigActionView({ CallCanister: { canister: p(canister), method: 'content_deploy', arg_json: arg } }, ctx);

  it('tells "no namespace" (redeploy the current bundle) from an empty one (delete every file)', () => {
    const current = deploy('{"canister":"casals-frontend"}');
    const wipe = deploy('{"canister":"casals-frontend","namespace":""}');
    const nul = deploy('{"canister":"casals-frontend","namespace":null}');
    assert.match(rows(current).find((r) => r.label === 'Bundle')!.value, /current bundle: frontend\/casals\/1/);
    for (const v of [wipe, nul]) {
      const b = rows(v).find((r) => r.label === 'Bundle')!;
      assert.equal(b.tone, 'warn');
      assert.match(b.note ?? '', /deletes every file/);
      assert.match(v.summary, /NO bundle/);
    }
    assert.notEqual(current.summary, wipe.summary);
  });

  it('always shows the argument as sent', () => {
    const v = deploy('{"canister":"casals-frontend","namespace":"frontend/casals/2"}');
    assert.match(at(v, 'arg_json')[0].value, /"namespace": "frontend\/casals\/2"/);
  });

  it('names the canister called, and gives no deploy reading when it is not the conductor', () => {
    const v = deploy('{"canister":"casals-frontend","namespace":"x"}', SIGNER);
    assert.match(v.summary, /^Call content_deploy on 2eqns-/);
    assert.doesNotMatch(v.blurb, /Publish a frontend bundle/);
    assert.ok(rows(v).some((r) => r.label === 'Not the conductor' && r.tone === 'warn'));
  });

  it('shows a namespace with characters that do not print as themselves escaped', () => {
    const v = deploy('{"canister":"casals-frontend","namespace":"frontend/casals\\u200b/1","bundle_sha256":"' + 'cd'.repeat(32) + '"}');
    const b = rows(v).find((r) => r.label === 'Bundle')!;
    assert.equal(b.value, '"frontend/casals\\u{200b}/1"');
    assert.equal(b.tone, 'warn');
  });

  it('warns when the bundle hash is not pinned', () => {
    assert.equal(rows(deploy('{"canister":"casals-frontend","namespace":"x"}')).find((r) => r.label === 'Bundle sha256')?.tone, 'warn');
  });

  it('shows the hash of the headers, and warns when it is not pinned', () => {
    const headers = (arg: string) => rows(deploy(`{"canister":"casals-frontend","namespace":"x","bundle_sha256":"ab"${arg}}`))
      .find((r) => r.label === 'Headers sha256');
    assert.equal(headers('')?.tone, 'warn');
    assert.equal(headers(',"props_sha256":"cd"')?.value, 'cd');
    assert.notEqual(headers(',"props_sha256":"cd"')?.tone, 'warn');
  });
});

describe('the rest of the committee actions', () => {
  it('SetPolicy is the Baton\'s commander policy', () => {
    const v = multisigActionView({ SetPolicy: { baton_id: p(FRONTEND), policy_json: '{"delegates":[]}' } }, ctx);
    assert.match(v.blurb, /commander policy/);
    assert.doesNotMatch(v.blurb, /approval policy/);
  });

  it('SetCanisterControllers shows an empty list, and warns that it leaves no controller', () => {
    const v = multisigActionView({ SetCanisterControllers: { canister_id: p(FRONTEND), controllers: [] } }, ctx);
    assert.equal(at(v, 'controllers')[0].value, '(none)');
    assert.equal(at(v, 'controllers')[0].tone, 'warn');
    assert.match(rows(v).find((r) => r.label === 'Change against Casals\' record')!.value, /removes: .*casals conductor/i);
  });

  it('ManageSigners shows an unchanged threshold too', () => {
    const v = multisigActionView({ ManageSigners: { add: [], remove: [p(SIGNER)], new_threshold: [] } }, ctx);
    assert.deepEqual(rows(v).map((r) => r.value), ['(none)', SIGNER, 'unchanged']);
  });

  it('an action this page does not know is shown as sent', () => {
    const v = multisigActionView({ FutureAction: { x: 1 } }, ctx);
    assert.equal(rows(v)[0].tone, 'raw');
    assert.match(v.warnings.join(' '), /does not know the action FutureAction/);
  });
});

describe('signer and commander changes, against the committee and the Baton as they are now', () => {
  const S1 = 'qhbym-qaaaa-aaaaa-aaafq-cai';
  const S2 = 'qsgjb-riaaa-aaaaa-aaaga-cai';
  const S3 = 'qvhpv-4qaaa-aaaaa-aaagq-cai';
  const BATON = 'renrk-eyaaa-aaaaa-aaada-cai';
  const now: MultisigViewContext = { ...ctx, signers: [S1, S2, S3], threshold: 2 };
  const label = (v: ApprovalView, name: string) => rows(v).find((r) => r.label === name);

  it('ManageSigners shows the signers now and after, and warns when the threshold goes down', () => {
    const v = multisigActionView({ ManageSigners: { add: [p(SIGNER)], remove: [p(S2)], new_threshold: [1n] } }, now);
    assert.equal(label(v, 'Signers now')!.value, [S1, S2, S3].join('\n'));
    assert.equal(label(v, 'Signers after')!.value, [S1, S3, SIGNER].join('\n'));
    const th = label(v, 'Threshold')!;
    assert.equal(th.tone, 'warn');
    assert.equal(th.value, '2 of 3 now → 1 of 3 after');
    assert.ok(v.warnings.some((w) => /goes down from 2 to 1.*any signer runs any proposal as soon as it is sent/.test(w)));
  });

  it('a threshold the committee would refuse is flagged, an unchanged one is shown plainly', () => {
    const refused = multisigActionView({ ManageSigners: { add: [], remove: [p(S2), p(S3)], new_threshold: [] } }, now);
    assert.equal(label(refused, 'Threshold')!.value, '2 of 3 now → 2 of 1 after');
    assert.ok(refused.warnings.some((w) => /refuses a threshold below one or above the number of its signers/.test(w)));
    const plain = multisigActionView({ ManageSigners: { add: [p(SIGNER)], remove: [], new_threshold: [] } }, now);
    assert.equal(label(plain, 'Threshold')!.value, '2 of 3 now → 2 of 4 after');
    assert.equal(label(plain, 'Threshold')!.tone, undefined);
  });

  it('says when the signers now could not be read, and compares a decided proposal with nothing', () => {
    const action = { ManageSigners: { add: [], remove: [p(S2)], new_threshold: [] } };
    assert.ok(multisigActionView(action, ctx).warnings.some((w) => /signers and threshold now could not be read/.test(w)));
    const decided = multisigActionView(action, { ...now, decided: true });
    assert.equal(label(decided, 'Signers now'), undefined);
    assert.ok(!decided.warnings.some((w) => /could not be read/.test(w)));
  });

  it('AddCommander on a commander that exists says it is replaced, with the capabilities and weight it loses', () => {
    const batonCommanders = { [BATON]: [
      { principal: S1, capabilities: ['submit_approval:managed_upgrade', 'execute:managed_upgrade'], weight: 2 },
      { principal: S2, capabilities: ['propose:managed_upgrade'] },
    ] };
    const v = multisigActionView({ AddCommander: { baton_id: p(BATON), commander: p(S1), capabilities: ['propose:managed_upgrade'] } }, { ...ctx, batonCommanders });
    const replaced = label(v, 'Replaces')!;
    assert.equal(replaced.tone, 'warn');
    assert.equal(replaced.value, `${S1}: submit_approval:managed_upgrade, execute:managed_upgrade · weight 2`);
    assert.ok(v.warnings.some((w) => /is a commander of this Baton already: it is replaced.*weighs 1 instead of 2/.test(w)));
    assert.equal(label(v, 'Commanders after')!.value, `${S2}: propose:managed_upgrade · weight 1\n${S1}: propose:managed_upgrade · weight 1`);
    assert.match(v.blurb, /is replaced: its capabilities and weight become these/);
    const fresh = multisigActionView({ AddCommander: { baton_id: p(BATON), commander: p(S3), capabilities: ['propose:managed_upgrade'] } }, { ...ctx, batonCommanders });
    assert.equal(label(fresh, 'Replaces'), undefined);
    assert.equal(label(fresh, 'New commander')!.value, S3);
  });

  it('RemoveCommander of a principal that is not a commander, and a Baton whose commanders were not read', () => {
    const batonCommanders = { [BATON]: [{ principal: S1, capabilities: ['propose:managed_upgrade'], weight: 1 }] };
    const v = multisigActionView({ RemoveCommander: { baton_id: p(BATON), commander: p(S3) } }, { ...ctx, batonCommanders });
    assert.equal(label(v, 'Not a commander')!.tone, 'warn');
    assert.equal(label(v, 'Commanders after')!.value, `${S1}: propose:managed_upgrade · weight 1`);
    const unread = multisigActionView({ AddCommander: { baton_id: p(BATON), commander: p(S3), capabilities: ['propose:managed_upgrade'] } }, ctx);
    assert.ok(unread.warnings.some((w) => /commanders now could not be read: whether this replaces a commander/.test(w)));
  });
});
