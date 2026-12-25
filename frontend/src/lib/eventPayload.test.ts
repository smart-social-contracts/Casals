import assert from 'node:assert/strict';
import { test } from 'node:test';
import { payloadShortening, payloadValueText, readablePayload } from './eventPayload.ts';

const cut = { cut: '"(record { admin = principal \\"aaaaa-aa\\"; ', bytes: 48211 };

test('a shortened value shows as its kept start, marked, with its full size', () => {
  assert.equal(payloadValueText(cut), `${cut.cut}… (shortened; 48,211 bytes in full)`);
  assert.equal(payloadValueText('app@2'), 'app@2');
  assert.equal(payloadValueText({ a: 1 }), '{"a":1}');
});

test('the payload for display keeps every argument, shortened ones marked, without the left-out count', () => {
  const p = readablePayload({ canister: 'app', install_arg: cut, '(dropped)': 3 });
  assert.deepEqual(Object.keys(p), ['canister', 'install_arg']);
  assert.match(p.install_arg, /shortened; 48,211 bytes in full/);
});

test('one sentence says what the event does not keep whole', () => {
  assert.equal(payloadShortening({ canister: 'app', install_arg: cut, '(dropped)': 3 }), 'Shortened: install_arg (48,211 bytes in full). 3 more arguments were not kept.');
  assert.equal(payloadShortening({ '(dropped)': 1 }), '1 more argument was not kept.');
  assert.equal(payloadShortening({ keys: ['canister', 'wasm'] }), 'Only the argument names were kept: canister, wasm.');
  assert.equal(payloadShortening({ canister: 'app' }), null);
  assert.equal(payloadShortening({ cut: 'x', bytes: 1, other: 2 }), null);
});
