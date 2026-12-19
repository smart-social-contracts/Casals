import assert from 'node:assert/strict';
import { test } from 'node:test';
import { duration, secondsLeft, stepSeconds, stepState, type StepTimes } from './uploadSteps.ts';

test('a step is todo, then active, then done; a failure marks only the step it hit', () => {
  const times: StepTimes = { hash: { start: 0, end: 1200 }, send: { start: 1200 } };
  assert.equal(stepState(times, '', 'hash'), 'done');
  assert.equal(stepState(times, '', 'send'), 'active');
  assert.equal(stepState(times, '', 'check'), 'todo');
  assert.equal(stepState(times, 'send', 'send'), 'failed');
  assert.equal(stepState(times, 'send', 'hash'), 'done');
});

test('a step counts its seconds while it runs and keeps them when it ends', () => {
  const times: StepTimes = { hash: { start: 1000, end: 3400 }, send: { start: 3400 } };
  assert.equal(stepSeconds(times, 99_000, 'hash'), 2);
  assert.equal(stepSeconds(times, 13_400, 'send'), 10);
  assert.equal(stepSeconds(times, 13_400, 'check'), null);
});

test('durations read as seconds, then minutes and seconds', () => {
  assert.equal(duration(45), '45 s');
  assert.equal(duration(125), '2 min 5 s');
});

test('time left follows the rate so far, and says nothing until there is a rate', () => {
  assert.equal(secondsLeft(3_000_000, 12_000_000, 6000), 18);
  assert.equal(secondsLeft(0, 12_000_000, 6000), null);
  assert.equal(secondsLeft(1_000_000, 12_000_000, 500), null);
  assert.equal(secondsLeft(12_000_000, 12_000_000, 6000), null);
});
