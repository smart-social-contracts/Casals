import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { describe, it } from 'node:test';
import {
  accountFor,
  batonFlag,
  candidArgRows,
  pythonTruthy,
  startWalk,
  textField,
  type Spec,
} from './approvalView.ts';
import { candidLabelHash, decodeCandid, principalText, quoteText } from './candidText.ts';
import { sha256Hex } from './sha256.ts';

// The asset canister's upgrade argument that hands Commit and ManagePermissions to a principal, as @dfinity/candid
// encodes `opt variant { Upgrade = record { set_permissions = opt record { prepare; commit; manage_permissions } } }`.
const SET_PERMISSIONS_HEX = '4449444c066d686c0387a3f6be0300f7dfb9b90c00eae892d40c006e016c01a7e286dc0c026b02fcb88b840303b0ced18403036e0401050100010002011d9924bed7dec3bbeda80f1a932de45e551bb4ec03ee0796314a06b1c302010a0000000000000001010101011d9924bed7dec3bbeda80f1a932de45e551bb4ec03ee0796314a06b1c302';
const SIGNER = '2eqns-rmzes-7npxw-dxpw2-qdy2s-mw6ix-svdo2-oya7o-a6ldc-sqgwh-bqe';

describe('candid text', () => {
  it('reads a message without the receiver\'s type, with field names it knows', () => {
    const d = decodeCandid(SET_PERMISSIONS_HEX);
    assert.equal(d.error, undefined);
    assert.match(d.text ?? '', /^\(opt variant \{ Upgrade = record \{ set_permissions = opt record \{ prepare = vec \{\}; commit = vec \{ principal "2eqns-/);
    assert.ok(d.text?.includes(`manage_permissions = vec { principal "${SIGNER}" }`));
    assert.equal(d.empty, false);
  });

  it('names an unknown field by its number, and escapes characters that do not print', () => {
    const d = decodeCandid('4449444c036d7b6e716c02307b317107717d00747e010207612262e2808b63d295fcd8ceb1aaaaab01050102225c41fbffffffffffffff0100070178');
    assert.equal(d.text, '("a\\"b\\u{200b}c", 12345678901234567890, blob "\\01\\02\\22\\5cA", -5 : int64, true, null, record { 48 = 7 : nat8; 49 = "x" })');
  });

  it('tells the empty argument from bytes that are not Candid, and keeps every byte in hex', () => {
    assert.deepEqual(decodeCandid('4449444c0000'), { size: 6, empty: true, hex: '4449444c0000', text: '()' });
    assert.equal(decodeCandid('').empty, true);
    const junk = decodeCandid('deadbeef');
    assert.equal(junk.text, null);
    assert.equal(junk.hex, 'deadbeef');
    assert.equal(decodeCandid('4449444c0000ff').text, null);
  });

  it('gives up on values that never end instead of looping', () => {
    const d = decodeCandid('4449444c016c0100000100');
    assert.equal(d.text, null);
    assert.match(d.error ?? '', /nest too deeply/);
  });

  it('hashes labels and writes principals the way Candid does', () => {
    assert.equal(candidLabelHash('Upgrade'), 0x3082dc7c); // the field id @dfinity/candid writes for Upgrade
    assert.equal(principalText(new Uint8Array()), 'aaaaa-aa');
    assert.equal(quoteText('a\u202eb'), '"a\\u{202e}b"');
  });
});

describe('sha256', () => {
  it('matches node:crypto, also on a module-sized input', () => {
    const big = new Uint8Array(1_200_003).map((_, i) => (i * 31) & 255);
    for (const input of [new Uint8Array(), new TextEncoder().encode('abc'), big]) {
      assert.equal(sha256Hex(input), createHash('sha256').update(input).digest('hex'));
    }
  });
});

describe('accountFor', () => {
  const spec: Spec = { name: textField('Name'), size: (v, at) => [{ label: 'Size', value: String(v), path: at.path }] };

  it('shows every field: known ones its way, the rest as sent and counted', () => {
    const at = startWalk();
    const rows = accountFor({ name: 'x', size: 3, extra: { deep: [1, 2] } }, spec, at);
    assert.deepEqual(rows.map((r) => r.path), ['name', 'size', 'extra']);
    assert.equal(rows[2].tone, 'raw');
    assert.match(rows[2].value, /"deep"/);
    assert.deepEqual(at.unknown, ['extra']);
  });

  it('falls back to the raw value when a known field renders as nothing', () => {
    const at = startWalk();
    const rows = accountFor({ name: 'x' }, { name: () => [] }, at);
    assert.equal(rows[0].tone, 'raw');
    assert.equal(rows[0].value, '"x"');
  });

  it('shows a value of the wrong shape raw, with the reason', () => {
    const at = startWalk();
    const rows = accountFor({ name: 42 }, spec, at);
    assert.equal(rows[0].tone, 'raw');
    assert.match(rows[0].note ?? '', /should be text/);
    assert.equal(accountFor('nope', spec, startWalk())[0].tone, 'raw');
  });

  it('does not treat inherited names as known fields', () => {
    const at = startWalk();
    const rows = accountFor(JSON.parse('{"constructor": 1, "__proto__": {"x": 1}}'), spec, at);
    assert.deepEqual(at.unknown.sort(), ['__proto__', 'constructor']);
    assert.equal(rows.length, 2);
  });

  it('escapes text that does not print as itself, and warns', () => {
    const at = startWalk();
    const rows = accountFor({ name: 'frontend/app\u200b' }, spec, at);
    assert.equal(rows[0].tone, 'warn');
    assert.equal(rows[0].value, '"frontend/app\\u{200b}"');
  });
});

describe('flags as the Baton reads them', () => {
  it('reads strings 0/false/no as false and every other string, the empty one too, as true', () => {
    for (const [v, want] of [['false', false], ['No', false], ['0', false], ['', true], ['yes', true], [false, false], [0, false], [1, true], [null, false]] as const) {
      assert.equal(batonFlag(v), want, String(v));
    }
    assert.equal(pythonTruthy('false'), true);
    assert.equal(pythonTruthy({}), false);
  });
});

describe('candidArgRows', () => {
  it('shows a non-empty argument decoded, warns, and adds every byte in hex', () => {
    const at = startWalk();
    const rows = candidArgRows(at, 'Install argument', SET_PERMISSIONS_HEX, 'The canister');
    assert.equal(rows[0].tone, 'warn');
    assert.match(rows[0].value, /set_permissions/);
    assert.equal(rows[1].value, SET_PERMISSIONS_HEX);
    assert.equal(at.warnings.length, 1);
  });

  it('says the empty argument is empty, and shows bytes that are not Candid in hex', () => {
    assert.match(candidArgRows(startWalk(), 'A', '4449444c0000', 'x')[0].value, /empty argument/);
    assert.match(candidArgRows(startWalk(), 'A', Uint8Array.from([]), 'x')[0].value, /no bytes/);
    const junk = candidArgRows(startWalk(), 'A', Uint8Array.from([1, 2, 3]), 'x');
    assert.match(junk[0].value, /not a Candid message/);
    assert.equal(junk[1].value, '010203');
  });
});
