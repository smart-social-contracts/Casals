// A deployment as its page shows it. Pure, so node:test can load it.
import type { Deployment, DeploymentStep, Wasm } from './api';
import { verCmp } from './artifacts.ts';
import { familyOf, versionOf } from './createCanisterForm.ts';

/** `realm-backend@0.8.2` → `v0.8.2`; a key without a version stays whole. */
export const versionLabel = (key: string): string => (versionOf(key) ? `v${versionOf(key)}` : key || 'unknown version');

export const newDeploymentPath = (canister: string, wasm = ''): string =>
  `/deployments/new?canister=${encodeURIComponent(canister)}${wasm ? `&wasm=${encodeURIComponent(wasm)}` : ''}`;
export const deploymentPath = (id: number): string => `/deployments/${id}`;

/** A deployment id an event names, when it is one (a whole number, 0 or more); null otherwise. An event's payload
 *  holds what the caller sent, so a link is built only from a real id. */
export function deploymentIdOf(v: unknown): number | null {
  if (typeof v === 'number' && Number.isSafeInteger(v) && v >= 0) return v;
  if (typeof v === 'string' && /^(0|[1-9]\d{0,15})$/.test(v) && Number.isSafeInteger(Number(v))) return Number(v);
  return null;
}

/** How the chosen WASM relates to what runs now. */
export type Change = 'newer' | 'older' | 'same' | 'same-code' | 'same-version' | 'unrelated';

export function changeOf(now: { wasm: string; wasm_hash: string }, next: Pick<Wasm, 'key' | 'sha256'>): Change {
  if (now.wasm_hash && now.wasm_hash === next.sha256) return now.wasm === next.key ? 'same' : 'same-code';
  if (!now.wasm || familyOf(now.wasm) !== familyOf(next.key)) return 'unrelated';
  const order = verCmp(versionOf(next.key), versionOf(now.wasm));
  return order > 0 ? 'newer' : order < 0 ? 'older' : 'same-version';
}

export const isFinished = (d: Pick<Deployment, 'step'>): boolean => ['done', 'failed', 'undone'].includes(d.step);

export interface TimelineRow {
  step: DeploymentStep;
  state: 'done' | 'active' | 'failed' | 'todo';
  /** How long it took, or has taken so far; null before it starts. */
  seconds: number | null;
}

const PATH: DeploymentStep[] = ['queued', 'snapshot', 'install', 'check'];

/** Every step that ran or is running, then the ones still ahead while nothing has gone wrong. */
export function timeline(d: Pick<Deployment, 'log' | 'step' | 'now' | 'restored' | 'untouched'>): TimelineRow[] {
  const rows: TimelineRow[] = [];
  d.log.forEach(([step, at], i) => {
    if (['done', 'failed', 'undone'].includes(step)) return;
    const next = d.log[i + 1];
    let state: TimelineRow['state'] = 'done';
    if (!next) state = 'active';
    else if (step === 'restore') state = next[0] !== 'restore' && (d.restored || d.untouched) ? 'done' : 'failed';
    else if (next[0] === 'restore' || next[0] === 'failed' || (step === 'undo' && next[0] === 'done')) state = 'failed';
    rows.push({ step, state, seconds: Math.max(0, (next ? next[1] : d.now) - at) });
  });
  const at = PATH.indexOf(d.step);
  return at < 0 ? rows : [...rows, ...PATH.slice(at + 1).map((step) => ({ step, state: 'todo' as const, seconds: null }))];
}

/** Whether a failed deployment got as far as trying to install. */
export const triedInstall = (d: Pick<Deployment, 'log'>): boolean => d.log.some(([step]) => step === 'install');
