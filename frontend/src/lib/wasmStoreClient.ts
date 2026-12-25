// Direct client for the `casals-store` certified-assets store.
//
// A browser upload never passes through casals-backend: the backend hands out
// a just-in-time Commit grant (begin_upload), the browser hashes the file and
// streams it with the asset canister's batch API (create_batch → create_chunk×n
// → commit_batch), then end_upload revokes the grant and reads back the size
// and sha256 the store computed on-chain.

import { Actor, type Identity } from '@dfinity/agent';
import { IDL } from '@dfinity/candid';
import { createHttpAgent } from './asyncAgent';
import { icHost, isLocalHost } from './ic-host';

export {
  WASM_NAMESPACE,
  formatBytes,
  formatUploadTime,
  hexToBytes,
  isWasmModule,
  parseWasmFilename,
  readWasmBytes,
  sha256Hex,
  storeKey,
  uploadEpochMs,
  wasmStorePath,
} from './wasmStorePath';
import { hexToBytes, keysToDelete, packPieces, storeKey } from './wasmStorePath';

// Mirrors certified-assets assets.did (a variant with fewer tags than the
// canister's is a valid Candid subtype, so only the operations we use are listed).
const assetStoreIdlFactory = ({ IDL: I }: { IDL: typeof IDL }) => {
  const CreateAsset = I.Record({
    key: I.Text,
    content_type: I.Text,
    max_age: I.Opt(I.Nat64),
    headers: I.Opt(I.Vec(I.Tuple(I.Text, I.Text))),
    enable_aliasing: I.Opt(I.Bool),
    allow_raw_access: I.Opt(I.Bool),
  });
  const SetAssetContent = I.Record({
    key: I.Text,
    content_encoding: I.Text,
    chunk_ids: I.Vec(I.Nat),
    last_chunk: I.Opt(I.Vec(I.Nat8)),
    sha256: I.Opt(I.Vec(I.Nat8)),
  });
  const Operation = I.Variant({
    CreateAsset,
    SetAssetContent,
    DeleteAsset: I.Record({ key: I.Text }),
  });
  return I.Service({
    create_batch: I.Func([I.Record({})], [I.Record({ batch_id: I.Nat })], []),
    create_chunk: I.Func(
      [I.Record({ batch_id: I.Nat, content: I.Vec(I.Nat8) })],
      [I.Record({ chunk_id: I.Nat })],
      [],
    ),
    create_chunks: I.Func(
      [I.Record({ batch_id: I.Nat, content: I.Vec(I.Vec(I.Nat8)) })],
      [I.Record({ chunk_ids: I.Vec(I.Nat) })],
      [],
    ),
    commit_batch: I.Func([I.Record({ batch_id: I.Nat, operations: I.Vec(Operation) })], [], []),
    delete_batch: I.Func([I.Record({ batch_id: I.Nat })], [], []),
    list: I.Func([I.Record({ start: I.Opt(I.Nat), length: I.Opt(I.Nat) })], [I.Vec(I.Record({
      key: I.Text,
      content_type: I.Text,
      encodings: I.Vec(I.Record({ content_encoding: I.Text, sha256: I.Opt(I.Vec(I.Nat8)), length: I.Nat, modified: I.Int })),
    }))], ['query']),
  });
};

async function storeActor(identity: Identity | undefined, canisterId: string) {
  const agent = createHttpAgent({ ...(identity ? { identity } : {}), host: icHost() });
  if (isLocalHost()) await agent.fetchRootKey();
  return Actor.createActor(assetStoreIdlFactory as unknown as Parameters<typeof Actor.createActor>[0], { agent, canisterId }) as unknown as {
    create_batch: (a: Record<string, never>) => Promise<{ batch_id: bigint }>;
    create_chunk: (a: { batch_id: bigint; content: Uint8Array }) => Promise<{ chunk_id: bigint }>;
    create_chunks: (a: { batch_id: bigint; content: Uint8Array[] }) => Promise<{ chunk_ids: bigint[] }>;
    commit_batch: (a: { batch_id: bigint; operations: unknown[] }) => Promise<void>;
    delete_batch: (a: { batch_id: bigint }) => Promise<void>;
    list: (a: { start: [] | [bigint]; length: [] | [bigint] }) => Promise<{ key: string; content_type: string; encodings: { content_encoding: string; sha256: [] | [Uint8Array]; length: bigint; modified: bigint }[] }[]>;
  };
}

export interface StoreFile {
  key: string;
  sha256: string;
  size: number;
  content_type: string;
  modified_ns: number;
}

const PAGES_AT_ONCE = 8;

/** Every store file (identity encoding) under `prefix`. */
export async function storeFiles(storeCanisterId: string, prefix = '/', identity?: Identity): Promise<StoreFile[]> {
  const actor = await storeActor(identity, storeCanisterId);
  const rows: Awaited<ReturnType<typeof actor.list>> = [];
  // The asset canister lists 100 keys a page. Queries are cheap and answer at once, so ask for PAGES_AT_ONCE pages
  // together: 4,573 keys (staging, Dec 2026) are 6 rounds, not 46.
  for (let start = 0; ; start += PAGES_AT_ONCE * 100) {
    const pages = await Promise.all(
      Array.from({ length: PAGES_AT_ONCE }, (_, i) => actor.list({ start: [BigInt(start + i * 100)], length: [] })),
    );
    for (const page of pages) rows.push(...page);
    if (pages.some((page) => page.length < 100)) break;
  }
  const hex = (b: Uint8Array) => Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
  return rows.filter((r) => r.key.startsWith(prefix)).flatMap((r) => {
    const enc = r.encodings.find((e) => e.content_encoding === 'identity');
    const sha = enc?.sha256[0];
    return enc && sha ? [{ key: r.key, sha256: hex(sha), size: Number(enc.length), content_type: r.content_type, modified_ns: Number(enc.modified) }] : [];
  });
}

/** key → sha256 hex of every store file under `prefix`. */
export async function listStore(storeCanisterId: string, prefix = '/', identity?: Identity): Promise<Record<string, string>> {
  return Object.fromEntries((await storeFiles(storeCanisterId, prefix, identity)).map((f) => [f.key, f.sha256]));
}

export interface UploadProgress {
  sent: number;
  total: number;
  chunks: number;
  chunksDone: number;
}

export interface UploadOptions {
  identity: Identity;
  storeCanisterId: string;
  key: string;
  bytes: Uint8Array;
  sha256Hex: string;
  contentType?: string;
  chunkBytes?: number;
  /** Chunks in flight at once. */
  parallel?: number;
  onProgress?: (p: UploadProgress) => void;
  /** Every piece is in: the store now assembles the file and checks its sha256 (commit_batch). */
  onCommit?: () => void;
}

/**
 * Stream `bytes` into the store at `key` with the batch API. The declared
 * sha256 makes the canister verify what it assembled; a mismatch fails the
 * commit rather than leaving a corrupt file behind. Re-uploading an existing
 * key replaces its content (CreateAsset is idempotent in our fork).
 */
export async function uploadToStore(opts: UploadOptions): Promise<void> {
  const chunkBytes = opts.chunkBytes ?? 1024 * 1024;
  const parallel = Math.max(1, opts.parallel ?? 3);
  const actor = await storeActor(opts.identity, opts.storeCanisterId);
  const total = opts.bytes.length;
  const chunkCount = Math.max(1, Math.ceil(total / chunkBytes));
  const progress: UploadProgress = { sent: 0, total, chunks: chunkCount, chunksDone: 0 };
  opts.onProgress?.(progress);

  const { batch_id } = await actor.create_batch({});
  try {
    const chunkIds: bigint[] = new Array(chunkCount);
    let next = 0;
    const worker = async () => {
      while (next < chunkCount) {
        const i = next++;
        const slice = opts.bytes.subarray(i * chunkBytes, Math.min(total, (i + 1) * chunkBytes));
        const { chunk_id } = await actor.create_chunk({ batch_id, content: slice });
        chunkIds[i] = chunk_id;
        progress.sent += slice.length;
        progress.chunksDone += 1;
        opts.onProgress?.({ ...progress });
      }
    };
    await Promise.all(Array.from({ length: Math.min(parallel, chunkCount) }, worker));

    opts.onCommit?.();
    await actor.commit_batch({
      batch_id,
      operations: [
        {
          CreateAsset: {
            key: opts.key,
            content_type: opts.contentType ?? 'application/wasm',
            max_age: [],
            headers: [],
            enable_aliasing: [],
            allow_raw_access: [],
          },
        },
        {
          SetAssetContent: {
            key: opts.key,
            content_encoding: 'identity',
            chunk_ids: chunkIds,
            last_chunk: [],
            sha256: [hexToBytes(opts.sha256Hex)],
          },
        },
      ],
    });
  } catch (e) {
    // Free the half-uploaded chunks; the grant is revoked by end_upload regardless.
    await actor.delete_batch({ batch_id }).catch(() => {});
    throw e;
  }
}

// ── bundles ────────────────────────────────────────────────────────────────

export interface BundleUploadFile {
  path: string;
  bytes: Uint8Array;
  sha256: string;
  contentType: string;
}

export interface BundleUploadProgress {
  /** bytes sent so far / to send */
  sent: number;
  total: number;
  filesDone: number;
  files: number;
  /** Pieces sent / to send, and the create_chunks calls that carry them: the time a bundle takes follows the calls. */
  chunksDone: number;
  chunks: number;
  callsDone: number;
  calls: number;
  phase: 'chunks' | 'commit' | 'done';
}

export interface BundleUploadOptions {
  identity: Identity;
  storeCanisterId: string;
  /** store namespace the bundle lives under, e.g. `frontend/web/main` */
  namespace: string;
  /** files to write (new or changed) */
  files: BundleUploadFile[];
  /** paths that left the bundle: deleted in the same commit */
  deletePaths?: string[];
  chunkBytes?: number;
  parallel?: number;
  onProgress?: (p: BundleUploadProgress) => void;
}

/**
 * Write a bundle into its store namespace as ONE batch: every changed file's
 * chunks, then a single commit_batch carrying CreateAsset + SetAssetContent
 * per file and DeleteAsset per path that left the bundle. The store certifies
 * the whole tree on commit, so a reader never sees a half-updated namespace,
 * and one grant window covers the whole release (docs/BUNDLES.md).
 */
export async function uploadBundleToStore(opts: BundleUploadOptions): Promise<void> {
  const chunkBytes = opts.chunkBytes ?? 1024 * 1024;
  const parallel = Math.max(1, opts.parallel ?? 3);
  const actor = await storeActor(opts.identity, opts.storeCanisterId);
  const total = opts.files.reduce((n, f) => n + f.bytes.length, 0);
  const progress: BundleUploadProgress = { sent: 0, total, filesDone: 0, files: opts.files.length, chunksDone: 0, chunks: 0, callsDone: 0, calls: 0, phase: 'chunks' };
  opts.onProgress?.({ ...progress });

  const { batch_id } = await actor.create_batch({});
  try {
    // every (file, chunk) pair, uploaded with bounded parallelism
    const jobs: { file: number; index: number; slice: Uint8Array }[] = [];
    const chunkIds: bigint[][] = opts.files.map((f) => {
      const n = Math.max(1, Math.ceil(f.bytes.length / chunkBytes));
      return new Array<bigint>(n);
    });
    opts.files.forEach((f, fi) => {
      const n = chunkIds[fi].length;
      for (let i = 0; i < n; i++) {
        jobs.push({ file: fi, index: i, slice: f.bytes.subarray(i * chunkBytes, Math.min(f.bytes.length, (i + 1) * chunkBytes)) });
      }
    });
    // Many pieces to a create_chunks call: 148 small files are a few calls, not 148 (each call is a round on the IC).
    const packs = packPieces(jobs.map((j) => j.slice.length));
    progress.chunks = jobs.length;
    progress.calls = packs.length;
    let next = 0;
    let single = false; // a store without create_chunks: one call per piece, as before
    const remaining = chunkIds.map((c) => c.length);
    const sendPack = async (pack: typeof jobs) => {
      if (!single) {
        try {
          const { chunk_ids } = await actor.create_chunks({ batch_id, content: pack.map((j) => j.slice) });
          return chunk_ids;
        } catch (e) {
          if (!/has no update method|method not found/i.test(String((e as Error)?.message ?? e))) throw e;
          single = true;
        }
      }
      const ids: bigint[] = [];
      for (const j of pack) ids.push((await actor.create_chunk({ batch_id, content: j.slice })).chunk_id);
      return ids;
    };
    const worker = async () => {
      while (next < packs.length) {
        const pack = packs[next++].map((i) => jobs[i]);
        const ids = await sendPack(pack);
        pack.forEach((job, k) => {
          chunkIds[job.file][job.index] = ids[k];
          progress.sent += job.slice.length;
          progress.chunksDone += 1;
          if (--remaining[job.file] === 0) progress.filesDone += 1;
        });
        progress.callsDone += 1;
        opts.onProgress?.({ ...progress });
      }
    };
    await Promise.all(Array.from({ length: Math.min(parallel, Math.max(1, packs.length)) }, worker));

    const operations: unknown[] = [];
    opts.files.forEach((f, fi) => {
      operations.push({
        CreateAsset: {
          key: storeKey(opts.namespace, f.path),
          content_type: f.contentType,
          max_age: [],
          headers: [],
          enable_aliasing: [],
          allow_raw_access: [],
        },
      });
      operations.push({
        SetAssetContent: {
          key: storeKey(opts.namespace, f.path),
          content_encoding: 'identity',
          chunk_ids: chunkIds[fi],
          last_chunk: [],
          sha256: [hexToBytes(f.sha256)],
        },
      });
    });
    for (const key of keysToDelete(opts.namespace, opts.deletePaths ?? [], opts.files.map((f) => f.path))) {
      operations.push({ DeleteAsset: { key } });
    }
    progress.phase = 'commit';
    opts.onProgress?.({ ...progress });
    await actor.commit_batch({ batch_id, operations });
    progress.phase = 'done';
    opts.onProgress?.({ ...progress });
  } catch (e) {
    await actor.delete_batch({ batch_id }).catch(() => {});
    throw e;
  }
}

/** Delete store files, 500 to a commit: each commit is one message with an instruction limit. */
export async function deleteFromStore(identity: Identity, storeCanisterId: string, keys: string[]): Promise<void> {
  const actor = await storeActor(identity, storeCanisterId);
  for (let i = 0; i < keys.length; i += 500) {
    const { batch_id } = await actor.create_batch({});
    await actor.commit_batch({ batch_id, operations: keys.slice(i, i + 500).map((key) => ({ DeleteAsset: { key } })) });
  }
}
