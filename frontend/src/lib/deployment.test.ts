import { test } from 'node:test';
import assert from 'node:assert/strict';
import { changeOf, deploymentIdOf, deploymentPath, isFinished, newDeploymentPath, timeline, triedInstall, versionLabel } from './deployment.ts';
import type { Deployment, DeploymentStep } from './api';

const at = (steps: string, more: Partial<Deployment> = {}) => {
  const log = steps.split(' ').map((s, i) => [s as DeploymentStep, 100 + i * 10] as [DeploymentStep, number]);
  return { log, step: log[log.length - 1][0], now: 100 + log.length * 10 - 4, restored: false, untouched: false, ...more };
};
const shown = (d: ReturnType<typeof at>) => timeline(d).map((r) => `${r.step}:${r.state}:${r.seconds}`);

test('a running deployment shows what is done, what runs, and what is left', () => {
  assert.deepEqual(shown(at('queued snapshot install')), ['queued:done:10', 'snapshot:done:10', 'install:active:6', 'check:todo:null']);
  assert.deepEqual(shown(at('queued')), ['queued:active:6', 'snapshot:todo:null', 'install:todo:null', 'check:todo:null']);
  assert.ok(!isFinished(at('queued snapshot')));
});

test('a finished deployment has no step left over', () => {
  assert.deepEqual(shown(at('queued snapshot install check done')), ['queued:done:10', 'snapshot:done:10', 'install:done:10', 'check:done:10']);
  assert.ok(isFinished(at('queued snapshot install check done')));
});

test('a failure marks the step that failed and whether the old version came back', () => {
  assert.deepEqual(shown(at('queued snapshot install restore failed', { restored: true })).slice(2), ['install:failed:10', 'restore:done:10']);
  assert.deepEqual(shown(at('queued snapshot install restore failed')).slice(2), ['install:failed:10', 'restore:failed:10']);
  assert.deepEqual(shown(at('queued snapshot install restore failed', { untouched: true })).slice(2), ['install:failed:10', 'restore:done:10']);
  assert.deepEqual(shown(at('queued snapshot install restore restore failed', { restored: true })).slice(3), ['restore:failed:10', 'restore:done:10']);
  assert.deepEqual(shown(at('queued snapshot install restore')).slice(2), ['install:failed:10', 'restore:active:6']);
  assert.deepEqual(shown(at('queued snapshot failed')), ['queued:done:10', 'snapshot:failed:10']);
  assert.ok(triedInstall(at('queued snapshot install restore failed')) && !triedInstall(at('queued snapshot failed')));
});

test('an undo is part of the same record', () => {
  assert.deepEqual(shown(at('queued snapshot install check done undo')).slice(4), ['undo:active:6']);
  assert.deepEqual(shown(at('queued snapshot install check done undo undone')).slice(4), ['undo:done:10']);
  assert.deepEqual(shown(at('queued snapshot install check done undo done')).slice(4), ['undo:failed:10']);
});

test('the change is judged by code first, then by version', () => {
  const now = { wasm: 'realm@0.8.0', wasm_hash: 'aa' };
  assert.equal(changeOf(now, { key: 'realm@0.8.2', sha256: 'bb' }), 'newer');
  assert.equal(changeOf(now, { key: 'realm@0.8.0-rc3', sha256: 'bb' }), 'older');
  assert.equal(changeOf(now, { key: 'realm@0.8.0', sha256: 'aa' }), 'same');
  assert.equal(changeOf(now, { key: 'realm@0.8.2', sha256: 'aa' }), 'same-code');
  assert.equal(changeOf(now, { key: 'realm@0.8.0', sha256: 'bb' }), 'same-version');
  assert.equal(changeOf(now, { key: 'other@1.0.0', sha256: 'bb' }), 'unrelated');
  assert.equal(changeOf({ wasm: '', wasm_hash: '' }, { key: 'realm@0.8.0', sha256: '' }), 'unrelated');
});

test('names and links', () => {
  assert.equal(versionLabel('realm-backend@0.8.2'), 'v0.8.2');
  assert.equal(versionLabel('plain'), 'plain');
  assert.equal(newDeploymentPath('My realm', 'a@1'), '/deployments/new?canister=My%20realm&wasm=a%401');
});

test('an event links to a deployment only by a real id', () => {
  assert.equal(deploymentIdOf(7), 7);
  assert.equal(deploymentIdOf('12'), 12);
  for (const bad of ['../../baton?id=x', '7/../../x', -1, 1.5, '01', '', null, undefined, {}, [7], Number.MAX_SAFE_INTEGER + 2]) {
    assert.equal(deploymentIdOf(bad), null, JSON.stringify(bad));
  }
  assert.equal(deploymentPath(deploymentIdOf(7)!), '/deployments/7');
});
