// What an upload page plans before it sends anything, and the pace it reports while it does: pure, so node:test can
// load it. The sending itself is lib/uploadJob.svelte.ts.

import type { UploadItem } from './api.ts';
import { PolicyError, PROPERTIES_FILE, propertiesFileText } from './assetProperties.ts';
import { bundleDiff, bundleHash, hashesOf, sha256HexOf, type BundleFile } from './bundle.ts';
import { packPieces, pathUnderNamespace, pieceSizes, storeKey, WASM_NAMESPACE, wasmStorePath } from './wasmStorePath.ts';

export interface PickedWasm {
  kind: 'wasm';
  id: string;
  fileName: string;
  family: string;
  version: string;
  bytes: Uint8Array;
  /** Size of the picked file, when it was gzipped. */
  packedSize: number;
  sha256: string;
  pin: boolean;
  canisterKind: 'backend' | 'frontend';
  /** '' infers it from the family name. */
  wasmType: string;
  /** '' follows the wasm type. */
  memoryKeep: '' | 'true' | 'false';
}

export interface PickedBundle {
  kind: 'bundle';
  id: string;
  fileName: string;
  namespace: string;
  files: BundleFile[];
  /** The bundle hash (docs/BUNDLES.md), over `files`: the properties file is outside it, as for the conductor. */
  hash: string;
  /** `.casals-assets.json`: its `.ic-assets.json5` resolved per file, as the CLI writes it (lib/assetProperties.ts);
   *  null when the bundle has no policy. */
  properties?: BundleFile | null;
}

export type Picked = PickedWasm | PickedBundle;

/** The store key of a WASM, the namespace of a bundle: what the upload row calls `target`. */
export function targetOf(p: Picked): string {
  return p.kind === 'wasm' ? storeKey(WASM_NAMESPACE, wasmStorePath(p.family, p.version)) : p.namespace.trim();
}

/** The catalog key a WASM is pinned under, as the upload window always named it. */
export function catalogKey(p: PickedWasm): string {
  return p.version.trim() ? `${p.family.trim()}@${p.version.trim()}` : p.family.trim();
}

export function nameOf(p: Picked): string {
  return p.kind === 'wasm' ? catalogKey(p) : p.namespace.trim();
}

/**
 * A bundle's own files and its `.casals-assets.json`, as `casals_cli/registry.py` publishes them: the policy
 * resolved over every file of the bundle; a properties file the bundle brought is replaced when it has a policy, and
 * kept as its properties when it has none. A policy this page cannot resolve as the CLI does stops the pick.
 */
export async function withProperties(read: BundleFile[]): Promise<{ files: BundleFile[]; properties: BundleFile | null; hash: string }> {
  let text: string | null;
  try {
    text = propertiesFileText(read);
  } catch (e) {
    if (!(e instanceof PolicyError)) throw e;
    throw new Error(
      `${e.message}. This page writes the frontend's asset headers (.casals-assets.json) only as the command line ` +
        'would: publish this bundle with the command line instead (a registry.bundles entry in the sheet, then ' +
        '`casals upgrade --content <namespace>`).',
    );
  }
  const files = read.filter((f) => f.path !== PROPERTIES_FILE);
  let properties = read.find((f) => f.path === PROPERTIES_FILE) ?? null;
  if (text !== null) {
    const bytes = new TextEncoder().encode(text);
    properties = { path: PROPERTIES_FILE, bytes, sha256: await sha256HexOf(bytes) };
  }
  return { files, properties, hash: await bundleHash(hashesOf(files)) };
}

/** A bundle's files as they go to the store: its own, and its properties file. */
export function bundleFilesOf(p: PickedBundle): BundleFile[] {
  return p.properties ? [...p.files, p.properties] : p.files;
}

export function sizeOf(p: Picked): number {
  return p.kind === 'wasm' ? p.bytes.length : bundleFilesOf(p).reduce((n, f) => n + f.bytes.length, 0);
}

export function namespaceOk(ns: string): boolean {
  const n = ns.trim();
  return /^[^\s/][^\s]*$/.test(n) && !n.split('/').includes('..') && !n.startsWith('wasm/') && n !== 'wasm';
}

export interface Comparison {
  /** new: not in the store; same: the store holds exactly this; changes: it replaces what the store holds there. */
  status: 'new' | 'same' | 'changes';
  /** Bytes to send. */
  bytes: number;
  /** Calls to the store that sending takes: one per 1 MiB piece of a WASM; a bundle's pieces packed many to a call. */
  pieces: number;
  /** Bundles: the files to write and to remove. */
  write: string[];
  remove: string[];
  unchanged: number;
  /** Bundles: `.casals-assets.json` written, unchanged, kept from an earlier upload (this bundle has no policy: it
   *  is never removed here), or neither. */
  properties?: 'write' | 'same' | 'kept' | 'none';
  /** Bundles: other bundles under the namespace whose files the upload would remove; it is refused then. */
  others?: { namespace: string; files: number }[];
}

/**
 * Other bundles under `ns` in the store: each folder below it that holds an `index.html` of its own (every bundle has
 * one at its root) and none of the uploaded bundle's files, with the files of it that `remove` would delete.
 */
export function bundlesUnder(ns: string, existing: Record<string, string>, incoming: string[], remove: string[]): { namespace: string; files: number }[] {
  const mine = new Set(incoming.flatMap((p) => p.split('/').slice(0, -1).map((_, i, parts) => parts.slice(0, i + 1).join('/'))));
  const roots = Object.keys(existing)
    .filter((p) => p.endsWith('/index.html'))
    .map((p) => p.slice(0, -'/index.html'.length))
    .filter((dir) => !mine.has(dir))
    .sort((a, b) => a.length - b.length);
  const out: { namespace: string; files: number }[] = [];
  for (const dir of roots) {
    if (out.some((o) => dir.startsWith(`${o.namespace.slice(ns.length + 1)}/`))) continue; // inside one already counted
    const files = remove.filter((p) => p.startsWith(`${dir}/`)).length;
    if (files) out.push({ namespace: `${ns}/${dir}`, files });
  }
  return out;
}

/** The pick's refusal when its upload would remove other bundles' files. */
export function othersRefusal(c: Comparison): string | null {
  if (!c.others?.length) return null;
  const list = c.others.map((o) => `${o.namespace} (${o.files} file${o.files === 1 ? '' : 's'})`).join(', ');
  return `Sending this would remove the files of other bundles under this namespace: ${list}. Upload it to a namespace ` +
    'of its own (like frontend/my-app/1.0.0), or delete those bundles first on the Artifacts page, which checks what uses them.';
}

/** The store client sends 1 MiB a call (wasmStoreClient). */
export const PIECE_BYTES = 1024 * 1024;
const piecesOf = (bytes: number) => Math.max(1, Math.ceil(bytes / PIECE_BYTES));

/** `p` against `store` (store key → sha256). */
export function compare(p: Picked, store: Record<string, string>): Comparison {
  if (p.kind === 'wasm') {
    const held = store[targetOf(p)];
    const status = !held ? 'new' : held === p.sha256 ? 'same' : 'changes';
    const sending = status !== 'same';
    return { status, bytes: sending ? p.bytes.length : 0, pieces: sending ? piecesOf(p.bytes.length) : 0, write: [], remove: [], unchanged: 0 };
  }
  const ns = targetOf(p);
  const existing: Record<string, string> = {};
  for (const [key, sha] of Object.entries(store)) {
    const path = pathUnderNamespace(key, ns);
    if (path) existing[path] = sha;
  }
  const files = bundleFilesOf(p);
  const diff = bundleDiff(existing, hashesOf(files));
  // The properties file carries the frontend's headers: an upload never removes it.
  diff.delete = diff.delete.filter((path) => path !== PROPERTIES_FILE);
  const writing = new Set(diff.upload);
  const written = files.filter((f) => writing.has(f.path));
  const status = !Object.keys(existing).length ? 'new' : diff.upload.length || diff.delete.length ? 'changes' : 'same';
  const properties = p.properties ? (writing.has(PROPERTIES_FILE) ? 'write' : 'same') : PROPERTIES_FILE in existing ? 'kept' : 'none';
  return {
    status,
    bytes: written.reduce((n, f) => n + f.bytes.length, 0),
    pieces: written.length ? packPieces(written.flatMap((f) => pieceSizes(f.bytes.length))).length : 0,
    write: diff.upload,
    remove: diff.delete,
    unchanged: diff.unchanged.length,
    properties,
    others: bundlesUnder(ns, existing, files.map((f) => f.path), diff.delete),
  };
}

/** What stops the list from being sent, by picked id: a name missing, a bad namespace, two picks for one target. */
export function problems(picked: Picked[]): Record<string, string> {
  const out: Record<string, string> = {};
  const seen = new Map<string, string>();
  for (const p of picked) {
    if (p.kind === 'wasm' && !p.family.trim()) out[p.id] = 'Give it a family name.';
    else if (p.kind === 'bundle' && !namespaceOk(p.namespace)) out[p.id] = 'Give it a store namespace, like frontend/my-app/1.0.0 (not under wasm/).';
    const target = targetOf(p);
    if (!out[p.id] && seen.has(target)) out[p.id] = `${seen.get(target)} already goes to ${target}.`;
    seen.set(target, p.fileName);
  }
  return out;
}

export interface Pace {
  /** Pieces sent (calls to the store), and the time spent sending them. */
  sentPieces: number;
  sendMs: number;
  /** Time spent on everything but sending (the store's check, the read-back, the pin), and over how many artifacts. */
  overheadMs: number;
  finished: number;
}

/** Per artifact until one has finished: a store check, a read-back and a pin, about 2 s each on a local network. */
export const OVERHEAD_GUESS_MS = 6000;

/**
 * Seconds until the whole upload ends: the pieces left at the pace seen so far, plus each artifact left at the
 * overhead seen so far. Pieces, not bytes: a bundle of 148 small files takes 148 calls, which a byte count misses.
 * Null until 2 s of sending give a pace.
 */
export function totalSecondsLeft(piecesLeft: number, itemsLeft: number, pace: Pace): number | null {
  if (itemsLeft <= 0) return 0;
  if (piecesLeft > 0 && (pace.sentPieces <= 0 || pace.sendMs < 2000)) return null;
  const sending = piecesLeft > 0 ? (piecesLeft * pace.sendMs) / pace.sentPieces : 0;
  const overhead = pace.finished ? pace.overheadMs / pace.finished : OVERHEAD_GUESS_MS;
  return Math.ceil((sending + itemsLeft * overhead) / 1000);
}

/**
 * Taking up an upload whose page closed: the picked file for each artifact it had not finished, by target and
 * sha256, so the same name with other bytes is not sent as if it were the one recorded.
 */
export function matchRecord(items: UploadItem[], picked: Picked[]): { found: Record<number, Picked>; missing: number[]; sent: Picked[]; extra: Picked[] } {
  const found: Record<number, Picked> = {};
  const used = new Set<string>();
  items.forEach((it, i) => {
    if (it.state === 'done' || it.state === 'skipped') return;
    const p = picked.find((c) => !used.has(c.id) && targetOf(c) === it.target && (c.kind === 'wasm' ? c.sha256 : c.hash) === it.sha256);
    if (p) {
      found[i] = p;
      used.add(p.id);
    }
  });
  const missing = items.flatMap((it, i) => (it.state !== 'done' && it.state !== 'skipped' && !found[i] ? [i] : []));
  const rest = picked.filter((p) => !used.has(p.id));
  const isSent = (p: Picked) => items.some((it) => (it.state === 'done' || it.state === 'skipped') && it.target === targetOf(p) && it.sha256 === (p.kind === 'wasm' ? p.sha256 : p.hash));
  return { found, missing, sent: rest.filter(isSent), extra: rest.filter((p) => !isSent(p)) };
}
