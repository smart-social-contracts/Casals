import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cyclesFromTc, tcText } from './cyclesField.ts';

test('TC text round-trips every whole number of cycles, whatever the locale', () => {
  for (const cycles of [0, 1, 999, 10 ** 12, 1.5e12, 2_000_000_000_000, 1500 * 10 ** 12, 123_456_789_012_345]) {
    assert.equal(cyclesFromTc(tcText(cycles)), cycles, String(cycles));
  }
  assert.equal(tcText(1500 * 10 ** 12), '1500');
  assert.equal(tcText(1.5e12), '1.5');
  assert.equal(tcText(undefined), '');
});

test('what is not digits and a dot is refused, not read as something else', () => {
  for (const bad of ['1,5', '1.500,5', '1 500', '1’500', '-1', '1e12', 'abc', '1.0000000000001', '.5']) {
    assert.equal(cyclesFromTc(bad), null, bad);
  }
  assert.equal(cyclesFromTc(''), 0);
  assert.equal(cyclesFromTc(' 2 TC '), 2 * 10 ** 12);
  assert.equal(cyclesFromTc('0.000000000001'), 1);
});
