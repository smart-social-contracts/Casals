import assert from 'node:assert/strict';
import { test } from 'node:test';
import { CASALS_BACKEND_LABEL, principalLabels } from './principalLabels.ts';

const conductor = 'aaaaa-bbbbb-ccccc-ddddd-cai';
const app = 'eeeee-fffff-ggggg-hhhhh-cai';
const ann = 'iiiii-jjjjj-kkkkk-lllll-mmmmm-nnnnn-ooooo-ppppp-qqqqq-rrrrr-sss';

test('an alias never replaces the conductor or a canister name', () => {
  const labels = principalLabels({
    canister_id: conductor,
    canisters: [{ canister_id: app, name: 'app' }],
    aliases: { [conductor]: 'my wallet', [app]: 'treasury', [ann]: 'Ann' },
  });
  assert.equal(labels.get(conductor), CASALS_BACKEND_LABEL);
  assert.equal(labels.get(app), 'app');
  assert.equal(labels.get(ann), 'Ann (alias, iiiii…r-sss)');
});

test("an alias that copies a trusted label is shown as an alias, with the principal's id", () => {
  const labels = principalLabels({ canister_id: conductor, canisters: [], aliases: { [ann]: CASALS_BACKEND_LABEL } });
  assert.equal(labels.get(ann), 'Casals backend (alias, iiiii…r-sss)');
  assert.notEqual(labels.get(ann), labels.get(conductor));
});

test('unseen characters in an alias are escaped, and only text names count', () => {
  const labels = principalLabels({ canisters: [], aliases: { [ann]: 'Ann\u202e', x: 5, y: '' } });
  assert.equal(labels.get(ann), 'Ann\\u{202e} (alias, iiiii…r-sss)');
  assert.ok(!labels.has('x') && !labels.has('y'));
});
