// The store as one list of artifacts: every WASM and every bundle, who uses
// it, and how the page searches and sorts them. Pure, so node:test can load it.
import type { CanisterRow, SectionRow, Wasm } from '$lib/api';
import type { StoreFile } from '$lib/wasmStoreClient';
import { parseWasmFilename } from './wasmStorePath.ts';

/**
 * Order two versions the way semver does: numbers compare as numbers, and a
 * pre-release (`0.8.0-rc3`) comes before its release (`0.8.0`). Names that are
 * not versions (`main`) sort below every version.
 */
export function verCmp(a: string, b: string): number {
  const parse = (v: string) => {
    const [, core, pre] = (v || '').match(/^v?([^-+]*)(?:-([^+]*))?/) ?? [];
    return { core: (core || '0').split('.').map((n) => parseInt(n, 10) || 0), pre: pre ?? '' };
  };
  const x = parse(a);
  const y = parse(b);
  for (let i = 0; i < Math.max(x.core.length, y.core.length); i++) {
    const d = (x.core[i] ?? 0) - (y.core[i] ?? 0);
    if (d !== 0) return d;
  }
  if (!x.pre || !y.pre) return (x.pre ? 0 : 1) - (y.pre ? 0 : 1);
  return x.pre.localeCompare(y.pre, 'en', { numeric: true });
}

/** Something that would break if the file went away. */
export interface Use {
  kind: 'canister' | 'template' | 'casals';
  name: string;
}

/** The module Casals itself installs while a baton ships a release (`src/batons.py`). */
const MAINTENANCE_WASM = 'casals-maintenance@1.0.0';

/** Every value stored under `field`, at any depth of a section template. */
function valuesOf(node: unknown, field: string): string[] {
  if (Array.isArray(node)) return node.flatMap((n) => valuesOf(n, field));
  if (!node || typeof node !== 'object') return [];
  return Object.entries(node).flatMap(([k, v]) => (k === field && typeof v === 'string' ? [v] : valuesOf(v, field)));
}

/** Every bundle namespace a section template's frontends will serve. */
export const templateContents = (sections: SectionRow[]): string[] => sections.flatMap((s) => valuesOf(s.template, 'content'));

function templateUses(sections: SectionRow[], field: string, value: string): Use[] {
  return sections
    .filter((s) => valuesOf(s.template, field).includes(value))
    .map((s) => ({ kind: 'template', name: s.name }));
}

/**
 * Who uses a catalog row: canisters that run it, and section templates that
 * new stands are built from. A canister whose own row left the catalog is
 * matched by module hash.
 */
export function wasmUses(w: Wasm, catalog: Wasm[], canisters: CanisterRow[], sections: SectionRow[]): Use[] {
  const known = new Set(catalog.map((c) => c.key));
  return [
    ...canisters
      .filter((c) => c.wasm === w.key || (!known.has(c.wasm) && !!c.wasm_hash && c.wasm_hash === w.sha256))
      .map((c): Use => ({ kind: 'canister', name: c.name })),
    ...templateUses(sections, 'wasm', w.key),
    ...(w.key === MAINTENANCE_WASM ? [{ kind: 'casals', name: 'Casals' } as Use] : []),
  ];
}

/**
 * Who uses a bundle namespace: the canisters serving it, and section templates.
 * `served` adds the matches `servedBundles` found for canisters with no `content`.
 */
export function bundleUses(namespace: string, canisters: CanisterRow[], sections: SectionRow[], served: Record<string, string[]> = {}): Use[] {
  return [
    ...canisters
      .filter((c) => c.content === namespace || served[c.name]?.includes(namespace))
      .map((c): Use => ({ kind: 'canister', name: c.name })),
    ...templateUses(sections, 'content', namespace),
  ];
}

/** Files a bundle carries for Casals and icp, which no canister serves. */
const CONFIG_FILE = /^\.(casals-|ic-assets\.json)/;

/**
 * The bundles a frontend could be serving: every file of the bundle is in
 * `live` (path → sha256) unchanged. The conductor does not record what its own
 * UI serves until the first upgrade. One build stored twice matches twice.
 */
export function servedBundles(live: Record<string, string>, bundles: Record<string, Record<string, string>>): string[] {
  return Object.keys(bundles).filter((ns) => {
    const files = Object.entries(bundles[ns]).filter(([path]) => !CONFIG_FILE.test(path));
    return files.length > 0 && files.every(([path, sha]) => live[path] === sha);
  });
}

/** `frontend/casals-ui/0.7.0` → name `frontend/casals-ui`, version `0.7.0`. */
export function splitNamespace(namespace: string): { name: string; version: string } {
  const cut = namespace.lastIndexOf('/');
  return cut < 0 ? { name: namespace, version: '' } : { name: namespace.slice(0, cut), version: namespace.slice(cut + 1) };
}

/** Store files by bundle namespace: one in `known` when the key is under it, else its first three segments. */
export function bundleFiles(files: StoreFile[], known: string[]): Record<string, StoreFile[]> {
  const out: Record<string, StoreFile[]> = Object.fromEntries(known.map((ns) => [ns, []]));
  for (const f of files) {
    if (f.key.startsWith(WASM_PREFIX)) continue;
    const parts = f.key.slice(1).split('/');
    const ns = known.find((k) => f.key.startsWith(`/${k}/`)) ?? parts.slice(0, Math.min(3, parts.length - 1)).join('/');
    (out[ns] ??= []).push(f);
  }
  return out;
}

const WASM_PREFIX = '/wasm/';

export interface Artifact {
  id: string;
  type: 'WASM' | 'Bundle';
  name: string;
  version: string;
  sha256: string;
  bytes: number;
  /** The store files it is made of. */
  keys: string[];
  modifiedNs: number;
  uses: Use[];
  /** `unauthorized`: a WASM file with no catalog row. `missing`: the store holds no file for it. */
  status: 'ok' | 'unauthorized' | 'missing';
  /** Catalog row of an authorized WASM. */
  wasm?: Wasm;
}

export interface StoreState {
  catalog: Wasm[];
  /** null until the store has been listed. */
  files: StoreFile[] | null;
  canisters: CanisterRow[];
  sections: SectionRow[];
  /** `servedBundles` matches by canister name. */
  served?: Record<string, string[]>;
  /** Bundle hash by namespace. */
  hashes?: Record<string, string>;
}

/** Everything the store holds or the catalog names, one row per version. */
export function listArtifacts({ catalog, files, canisters, sections, served, hashes = {} }: StoreState): Artifact[] {
  const byKey = new Map((files ?? []).map((f) => [f.key, f]));
  const pinned = new Set(catalog.map((w) => w.path));
  const wasmRow = (w: Wasm, file: StoreFile | undefined, status: Artifact['status']): Artifact => {
    const [name, ...version] = w.key.split('@');
    return {
      id: `${status === 'unauthorized' ? 'file' : 'wasm'}:${status === 'unauthorized' ? w.path : w.key}`,
      type: 'WASM',
      name,
      version: version.join('@'),
      sha256: w.sha256,
      bytes: file?.size ?? 0,
      keys: file ? [file.key] : [],
      modifiedNs: file?.modified_ns ?? 0,
      uses: wasmUses(w, catalog, canisters, sections),
      status,
      ...(status === 'unauthorized' ? {} : { wasm: w }),
    };
  };
  const unpinned = (files ?? []).filter((f) => f.key.startsWith(WASM_PREFIX) && !pinned.has(f.key)).map((f) => {
    const { family, version } = parseWasmFilename(f.key);
    return wasmRow({ key: version ? `${family}@${version}` : family, path: f.key, sha256: f.sha256 } as Wasm, f, 'unauthorized');
  });
  const known = [...new Set([...canisters.map((c) => c.content), ...templateContents(sections)].filter(Boolean))];
  const bundles = files ? Object.entries(bundleFiles(files, known)) : [];
  return [
    ...catalog.map((w) => wasmRow(w, byKey.get(w.path), files && !byKey.has(w.path) ? 'missing' : 'ok')),
    ...unpinned,
    ...bundles.map(([ns, fs]): Artifact => ({
      id: `bundle:${ns}`,
      type: 'Bundle',
      ...splitNamespace(ns),
      sha256: hashes[ns] ?? '',
      bytes: fs.reduce((n, f) => n + f.size, 0),
      keys: fs.map((f) => f.key),
      modifiedNs: Math.max(0, ...fs.map((f) => f.modified_ns)),
      uses: bundleUses(ns, canisters, sections, served),
      status: fs.length ? 'ok' : 'missing',
    })),
  ];
}

/** The bundle's store namespace, or the WASM's `family@version`. */
export const refOf = (a: Artifact): string => [a.name, a.version].filter(Boolean).join(a.type === 'WASM' ? '@' : '/');

export const useLabel = (u: Use): string => (u.kind === 'template' ? `new stands in ${u.name}` : u.name);

/** True when every word of `query` appears in the name, version, hash, type, users or `extra`. */
export function matchesQuery(a: Artifact, query: string, extra: string[] = []): boolean {
  const text = [a.name, a.version, refOf(a), a.sha256, a.type, ...a.uses.map(useLabel), ...extra].join('\n').toLowerCase();
  return query.toLowerCase().split(/\s+/).every((word) => text.includes(word));
}

export type SortKey = 'name' | 'version' | 'type' | 'use' | 'size' | 'uploaded';

const COMPARE: Record<SortKey, (a: Artifact, b: Artifact) => number> = {
  name: (a, b) => a.name.localeCompare(b.name, 'en'),
  version: (a, b) => verCmp(a.version, b.version),
  type: (a, b) => a.type.localeCompare(b.type, 'en'),
  use: (a, b) => Number(!a.uses.length) - Number(!b.uses.length),
  size: (a, b) => a.bytes - b.bytes,
  uploaded: (a, b) => a.modifiedNs - b.modifiedNs,
};

/** Sorted by `key`; ties go by name, then newest version first. */
export function sortArtifacts(rows: Artifact[], key: SortKey, asc: boolean): Artifact[] {
  return [...rows].sort((a, b) =>
    COMPARE[key](a, b) * (asc ? 1 : -1) || COMPARE.name(a, b) || COMPARE.version(b, a) || COMPARE.type(a, b));
}

/**
 * Store files to erase when `rows` go. A file another catalog row still points
 * at stays: two rows can pin the same file.
 */
export function keysToErase(rows: Artifact[], catalog: Wasm[]): string[] {
  const going = new Set(rows.flatMap((a) => (a.wasm ? [a.wasm.key] : [])));
  const kept = new Set(catalog.filter((w) => !going.has(w.key)).map((w) => w.path));
  return [...new Set(rows.flatMap((a) => a.keys))].filter((k) => !kept.has(k));
}
