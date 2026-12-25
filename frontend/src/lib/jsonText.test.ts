import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { batonActionView } from './batonActionViews.ts';
import { escapeUnseen, hasUnseenCharacters } from './candidText.ts';
import { exactNumberText, jsonAsSent, jsonValueText, parseJsonExact } from './jsonText.ts';
import { multisigActionView } from './multisigActionViews.ts';

describe('JSON text is shown as sent', () => {
  const sent = '{"to":"x","amount":12345678901234567891,"to":"y"}';

  it('keeps every token: the big number\'s digits and both "to" keys', () => {
    const j = jsonAsSent(sent);
    assert.equal(j.text, '{\n  "to": "x",\n  "amount": 12345678901234567891,\n  "to": "y"\n}');
    assert.equal(j.text.replace(/\s+/g, ''), sent);
  });

  it('names every key written twice in one object, nested ones by their path', () => {
    assert.deepEqual(jsonAsSent(sent).duplicates, ['to']);
    assert.deepEqual(jsonAsSent('{"a":[{"k":1},{"k":1,"k":2}],"b":{"c":{"d":1,"d":2}}}').duplicates, ['a[1].k', 'b.c.d']);
    assert.deepEqual(jsonAsSent('{"a":{"k":1},"b":{"k":1}}').duplicates, []);
  });

  it('moves whitespace outside strings only, and shows text that is not JSON as written', () => {
    assert.equal(jsonAsSent('{ "a b" : [ ] , "c":{} }').text, '{\n  "a b": [],\n  "c": {}\n}');
    const bad = jsonAsSent('{"a": 1,}');
    assert.equal(bad.valid, false);
    assert.equal(bad.text, '{"a": 1,}');
  });

  it('escapes characters that do not print as themselves, keys included', () => {
    const j = jsonAsSent('{"na\u202eme":"x\u2028y"}');
    assert.equal(j.text, '{\n  "na\\u{202e}me": "x\\u{2028}y"\n}');
    assert.equal(j.unseen, true);
  });

  it('a committee CallCanister shows its argument as sent and warns about the duplicate key', () => {
    const v = multisigActionView({ CallCanister: { canister: { toText: () => 'aaaaa-aa' }, method: 'transfer', arg_json: sent } }, { conductorId: 'rrkah-fqaaa-aaaaa-aaaaq-cai' });
    const rows = v.blocks[0].rows;
    assert.match(rows.find((r) => r.label === 'Argument')!.value, /12345678901234567891/);
    assert.equal(rows.find((r) => /keys written twice/.test(r.label))?.tone, 'warn');
    assert.ok(v.warnings.some((w) => /keeps the last one written/.test(w)));
  });

  it('SetPolicy shows the policy as sent', () => {
    const v = multisigActionView({ SetPolicy: { baton_id: { toText: () => 'aaaaa-aa' }, policy_json: '{"delegates":[],"delegates":[{"principal":"x"}]}' } });
    assert.ok(v.blocks[0].rows.some((r) => /keys written twice/.test(r.label)));
  });
});

describe('numbers keep the digits they were sent with', () => {
  it('parseJsonExact remembers a number JS would round, and only those', () => {
    const o = parseJsonExact('{"big":12345678901234567891,"one":1.0,"small":42}') as Record<string, number>;
    assert.equal(exactNumberText(o.big, o, 'big'), '12345678901234567891');
    assert.equal(exactNumberText(o.one, o, 'one'), '1.0');
    assert.equal(exactNumberText(o.small, o, 'small'), '42');
    assert.match(exactNumberText(o.big), /rounded/);
    assert.equal(jsonValueText(o), '{\n  "big": 12345678901234567891,\n  "one": 1.0,\n  "small": 42\n}');
  });

  it('a Baton payload read from JSON shows its large numbers with every digit, in known and unknown fields', () => {
    const record = parseJsonExact(`{"action_type":"stand_release","payload":{"release":{"label":"x"},"members":[],
      "not_before":1798151486869619181,"later":{"amount":98765432109876543210}}}`) as Parameters<typeof batonActionView>[0];
    const rows = batonActionView(record).blocks.flatMap((b) => b.rows);
    assert.match(rows.find((r) => r.path === 'not_before')!.value, /\(1798151486869619181 ns\)$/);
    assert.match(rows.find((r) => r.path === 'later')!.value, /98765432109876543210/);
  });

  it('a large number whose digits were not kept is marked as rounded', () => {
    const rows = batonActionView({ action_type: 'stand_release', payload: { release: { label: 'x' }, members: [], later: 98765432109876543210 } }).blocks.flatMap((b) => b.rows);
    assert.match(rows.find((r) => r.path === 'later')!.value, /rounded/);
  });
});

describe('unseen characters, by Unicode property', () => {
  it('catches separators, odd spaces, tags, fillers and the braille blank, not the plain space', () => {
    for (const ch of ['\u2028', '\u2029', '\u00a0', '\u2003', '\u202f', '\u205f', '\u3000', '\u2800', '\u{1d173}', '\u{e0041}', '\u{e0fff}', '\u3164', '\u200b', '\u202e', '\ufeff']) {
      assert.equal(hasUnseenCharacters(`a${ch}b`), true, ch.codePointAt(0)!.toString(16));
    }
    assert.equal(hasUnseenCharacters('a b-c_d.é漢'), false);
    assert.equal(escapeUnseen('a\u202eb\nc'), 'a\\u{202e}b\nc');
  });

  it('an unknown field\'s name and value reach the page escaped', () => {
    const v = batonActionView({ action_type: 'controller_grant', payload: { targets: [], principal: 'aaaaa-aa', 'evil\u202ename': 'v\u202ealue' } });
    const raw = v.blocks.flatMap((b) => b.rows).find((r) => r.tone === 'raw')!;
    assert.equal(raw.label, 'evil\\u{202e}name');
    assert.equal(raw.value, '"v\\u{202e}alue"');
    assert.ok(v.unknown.includes('evil\\u{202e}name'));
    for (const text of [v.summary, ...v.warnings, ...v.blocks.flatMap((b) => [b.title, ...b.rows.flatMap((r) => [r.label, r.value, r.note ?? ''])])]) {
      assert.equal(hasUnseenCharacters(text.replace(/[\n\t]/g, '')), false, text);
    }
  });
});

describe('ids the page could not compare are said so', () => {
  const p = (t: string) => ({ toText: () => t });
  it('UpgradeCanister warns when Casals\' store id is not known', () => {
    const v = multisigActionView({ UpgradeCanister: { canister_id: p('aaaaa-aa'), store: p('ryjl3-tyaaa-aaaaa-aaaba-cai'), key: 'k', sha256: new Uint8Array(32), arg: new Uint8Array(), wasm_memory_keep: false } });
    const store = v.blocks[0].rows.find((r) => r.path === 'store')!;
    assert.equal(store.tone, 'warn');
    assert.match(store.note ?? '', /not known here/);
  });

  it('ApplySheet warns when the conductor\'s id is not known', () => {
    const v = multisigActionView({ ApplySheet: { casals_backend: p('aaaaa-aa'), plan_hash: 'h', confirm_destructive: false, max_items: 10n } });
    assert.equal(v.blocks[0].rows.find((r) => r.path === 'casals_backend')!.tone, 'warn');
  });
});

describe('a managed upgrade does not wait for not_before', () => {
  it('shows the field and says the upgrade runs once approved', () => {
    const v = batonActionView({ action_type: 'managed_upgrade', payload: { targets: [], not_before: 1798151486869619181 } });
    const nb = v.blocks.flatMap((b) => b.rows).find((r) => r.path === 'not_before')!;
    assert.equal(nb.tone, 'warn');
    assert.match(nb.note ?? '', /does not wait/);
    assert.deepEqual(v.unknown, []);
  });
});
