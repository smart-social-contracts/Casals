// What an upload page plans before it sends anything, and the pace it reports while it does: pure, so node:test can
// load it. The sending itself is lib/uploadJob.svelte.ts.

import type { UploadItem } from './api.ts';
import { bundleDiff, hashesOf, type BundleFile } from './bundle.ts';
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
  /** The bundle hash (docs/BUNDLES.md). */
  hash: string;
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

export function sizeOf(p: Picked): number {
  return p.kind === 'wasm' ? p.bytes.length : p.files.reduce((n, f) => n + f.bytes.length, 0);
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
  const diff = bundleDiff(existing, hashesOf(p.files));
  const writing = new Set(diff.upload);
  const written = p.files.filter((f) => writing.has(f.path));
  const status = !Object.keys(existing).length ? 'new' : diff.upload.length || diff.delete.length ? 'changes' : 'same';
  return {
    status,
    bytes: written.reduce((n, f) => n + f.bytes.length, 0),
    pieces: written.length ? packPieces(written.flatMap((f) => pieceSizes(f.bytes.length))).length : 0,
    write: diff.upload,
    remove: diff.delete,
    unchanged: diff.unchanged.length,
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
