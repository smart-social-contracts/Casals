/**
 * "Deploy frontend bundle" — the pure parts shared by the List toolbar modal
 * and the multisig proposal form. Imports pure modules only (node --test runs
 * the tests without a bundler).
 *
 * A frontend serves a *bundle*: the files of one store namespace, named by
 * the canister's `content`. Shipping is the conductor's `content_deploy`
 * (all rounds, one call); the multisig reaches it through `CallCanister`.
 */

import type { CanisterRow, ContentDeploy } from './api';
import { PROPERTIES_FILE } from './assetProperties.ts';
import { callEnded } from './callError.ts';
import { storeKey } from './wasmStorePath.ts';

/** The conductor method both entry points call. */
export const DEPLOY_CONTENT_METHOD = 'content_deploy';

/** canister name → store namespace, for every frontend that serves one. */
export function contentByCanister(canisters: Pick<CanisterRow, 'name' | 'content'>[]): Map<string, string> {
  return new Map(canisters.filter((c) => c.content.trim()).map((c) => [c.name, c.content.trim()]));
}

/** Namespaces worth offering: every canister's `content`. */
export function knownContentNamespaces(canisters: Pick<CanisterRow, 'name' | 'content'>[]): string[] {
  return [...new Set(contentByCanister(canisters).values())].sort();
}

/** The namespace a canister ships by default, else ''. */
export function defaultNamespaceFor(canisters: Pick<CanisterRow, 'name' | 'content'>[], canisterName: string): string {
  return contentByCanister(canisters).get(canisterName) ?? '';
}

/** A store namespace is a slash-separated path outside `wasm/` (mirrors the upload dialog). */
export function namespaceOk(ns: string): boolean {
  const s = ns.trim();
  return /^[^\s/][^\s]*$/.test(s) && !s.split('/').includes('..') && !s.startsWith('wasm/') && s !== 'wasm';
}

export interface DeployBundleArgs {
  canister: string;
  namespace: string;
  /** Store bundle hash the caller saw; the conductor refuses to write if the store changed. */
  bundle_sha256?: string;
  /** Hash of the bundle's asset properties the caller saw (`propsHash`): `bundle_sha256` covers the files only. */
  props_sha256?: string;
}

/** The hash of a namespace's asset properties (headers, cache rules) in a store listing; of nothing when it has none. */
export const propsHash = (keys: Record<string, string>, namespace: string): string =>
  keys[storeKey(namespace, PROPERTIES_FILE)] ?? 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855';

/** The JSON `content_deploy` takes — what a `CallCanister` proposal carries as `arg_json`. */
export function deployBundleArgJson(args: DeployBundleArgs): string {
  const out: Record<string, string> = { canister: args.canister.trim(), namespace: args.namespace.trim() };
  for (const key of ['bundle_sha256', 'props_sha256'] as const) {
    const h = (args[key] ?? '').trim().toLowerCase();
    if (h) out[key] = h;
  }
  return JSON.stringify(out);
}

/** How long the conductor may say nothing of a copy: it keeps a canister to one first round that long (src/locks.py). */
export const SILENT_MS = 15 * 60 * 1000;

export interface CopyCalls {
  /** The `content_deploy` call. */
  send: () => Promise<ContentDeploy>;
  /** `content_status`. */
  ask: () => Promise<ContentDeploy[]>;
  /** Waits before the next question; false once nobody waits for the answer. */
  pause: () => Promise<boolean>;
  /** The call got no answer, so the conductor is asked instead. */
  onlost: () => void;
  onnews: (rec: ContentDeploy) => void;
  now?: () => number;
}

/** `unknown`: the conductor's record does not tell, so the copy may have ended either way. */
export type CopyEnd = { status: 'done' | 'failed' | 'unknown'; error: string };

/**
 * Sends a copy and follows it to its end, by the conductor's record when the call itself gets no answer. The record read
 * before the call is another copy's: a conductor before 0.8.2 shows it until the first round of this one has ended.
 */
export async function runCopy(canister: string, calls: CopyCalls): Promise<CopyEnd | null> {
  const { send, ask, pause, onlost, onnews, now = Date.now } = calls;
  const find = async () => (await ask()).find((r) => r.canister === canister);
  const before = await find();
  let heard = now();
  let rec: ContentDeploy | undefined;
  try {
    rec = await send();
  } catch (e) {
    if (callEnded(e)) return { status: 'failed', error: (e as Error).message };
    onlost();
    if (before?.status === 'running') return { status: 'unknown', error: '' }; // its record would pass for this one's
  }
  for (;;) {
    if (rec && rec.status !== 'running') return { status: rec.status, error: rec.error };
    if (rec) onnews(rec);
    if (!(await pause())) return null;
    try {
      const found = await find();
      rec = before && found?.at === before.at && found.status === before.status ? undefined : found;
    } catch {
      rec = undefined;
      continue;
    }
    if (rec) heard = now();
    else if (now() - heard > SILENT_MS) return { status: 'unknown', error: '' };
  }
}

/** The conductor's refusal of a copy while another one, or an upgrade, works on the canister. */
export const isBusy = (error: string): boolean => / is (already|still) running$/.test(error);
