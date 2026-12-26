// The upload this tab is sending. It lives outside any page, so moving around Casals does not stop it; the header
// shows it and links back to /artifacts/upload/<id>. Closing or reloading the tab does stop it: the browser is the
// one sending, and it cannot keep the picked files across a reload. The conductor keeps the record (src/uploads.py).

import { get } from 'svelte/store';
import { uploadFinish, uploadItem, uploadStart, wasmAuthorize } from './api';
import { identity } from './auth';
import { PROPERTIES_FILE } from './assetProperties';
import { bundleHash, contentTypeFor } from './bundle';
import { bundleFilesOf, catalogKey, nameOf, sizeOf, targetOf, totalSecondsLeft, type Comparison, type Pace, type Picked } from './uploadPlan';
import type { StepTimes } from './uploadSteps';
import { storeFiles, uploadBundleToStore, uploadToStore } from './wasmStoreClient';
import { pathUnderNamespace, storeKey, upgradeMemoryKeepForWasm } from './wasmStorePath';

export type RowState = 'waiting' | 'sending' | 'checking' | 'reading' | 'pinning' | 'done' | 'failed' | 'skipped' | 'stopped';

export interface JobRow {
  /** Its place in the conductor's record. */
  index: number;
  pickedId: string;
  kind: 'wasm' | 'bundle';
  name: string;
  target: string;
  size: number;
  packedSize: number;
  sha256: string;
  plan: Comparison;
  pin: boolean;
  state: RowState;
  sent: number;
  pieces: number;
  piecesDone: number;
  times: StepTimes;
  failedStep: string;
  error: string;
  storeSha: string;
  files: number;
  pinned: boolean;
}

const FINISHED: RowState[] = ['done', 'failed', 'skipped', 'stopped'];
const HEARTBEAT_MS = 60_000;

export class UploadJob {
  id = $state(0);
  rows = $state<JobRow[]>([]);
  phase = $state<'starting' | 'running' | 'done'>('starting');
  error = $state('');
  grantUntil = $state(0);
  started = Date.now();
  ended = $state(0);
  now = $state(Date.now());
  pace = $state<Pace>({ sentPieces: 0, sendMs: 0, overheadMs: 0, finished: 0 });
  #picked = new Map<string, Picked>();
  #tick: ReturnType<typeof setInterval> | undefined;
  #said = Date.now();

  get bytesTotal() {
    return this.rows.reduce((n, r) => n + r.plan.bytes, 0);
  }
  get bytesSent() {
    return this.rows.reduce((n, r) => n + Math.min(r.sent, r.plan.bytes), 0);
  }
  get piecesTotal() {
    return this.rows.reduce((n, r) => n + r.plan.pieces, 0);
  }
  get piecesSent() {
    return this.rows.reduce((n, r) => n + (FINISHED.includes(r.state) ? r.plan.pieces : Math.min(r.piecesDone, r.plan.pieces)), 0);
  }
  get finishedCount() {
    return this.rows.filter((r) => FINISHED.includes(r.state)).length;
  }
  get failedCount() {
    return this.rows.filter((r) => r.state === 'failed').length;
  }
  get secondsLeft(): number | null {
    if (this.phase === 'done') return 0;
    return totalSecondsLeft(this.piecesTotal - this.piecesSent, this.rows.length - this.finishedCount, this.pace);
  }

  /** Open the upload on the conductor (or take one up again, `resume`), then send in the background; returns its id. */
  async start(picked: Picked[], plans: Comparison[], opts: { pin: boolean; resume?: { id: number; indexes: number[] } }): Promise<number> {
    picked.forEach((p) => this.#picked.set(p.id, p));
    const opened = opts.resume
      ? await uploadStart({ id: opts.resume.id })
      : await uploadStart({ items: picked.map((p) => ({ name: nameOf(p), kind: p.kind, target: targetOf(p), size: sizeOf(p), sha256: hash(p) })) });
    this.id = opened.id;
    this.grantUntil = opened.expires_at;
    this.rows = picked.map((p, i) => ({
      index: opts.resume ? opts.resume.indexes[i] : i, pickedId: p.id, kind: p.kind, name: nameOf(p), target: targetOf(p),
      size: sizeOf(p), packedSize: p.kind === 'wasm' ? p.packedSize : 0, sha256: hash(p), plan: plans[i],
      pin: opts.pin && p.kind === 'wasm' && p.pin, state: 'waiting', sent: 0, pieces: 0, piecesDone: 0,
      times: { hash: { start: this.started, end: this.started } }, failedStep: '', error: '', storeSha: '', files: 0, pinned: false,
    }));
    this.phase = 'running';
    this.#tick = setInterval(() => {
      this.now = Date.now();
      // A minute of sending without news would look, from the record, like a page that closed (QUIET_SECS).
      if (this.now - this.#said > HEARTBEAT_MS) {
        const busy = this.rows.find((r) => r.state === 'sending' || r.state === 'checking');
        if (busy) this.#report(busy, 'sending');
      }
    }, 1000);
    window.addEventListener('beforeunload', holdTab);
    void this.#run(opened.store_id);
    return opened.id;
  }

  async #run(storeId: string) {
    const after: Promise<void>[] = [];
    for (const row of this.rows) {
      const p = this.#picked.get(row.pickedId)!;
      if (row.plan.status === 'same') {
        row.state = 'skipped';
        this.#report(row, 'skipped');
        if (row.pin && p.kind === 'wasm') after.push(this.#pin(row, p));
        continue;
      }
      this.#report(row, 'sending');
      try {
        await this.#send(row, p, storeId);
      } catch (e) {
        this.#fail(row, row.times.check && !row.times.check.end ? 'check' : 'send', reason(e));
        continue;
      }
      // The read-back and the pin wait on the conductor: the next artifact starts sending meanwhile.
      after.push(this.#readBack(row, p, storeId));
    }
    await Promise.all(after);
    try {
      await uploadFinish(this.id);
    } catch (e) {
      this.error = `The conductor did not close the upload: ${reason(e)}. Its write access ends on its own within the hour.`;
    }
    this.phase = 'done';
    this.ended = this.now = Date.now();
    clearInterval(this.#tick);
    window.removeEventListener('beforeunload', holdTab);
  }

  async #send(row: JobRow, p: Picked, storeId: string) {
    const id = get(identity);
    if (!id) throw new Error('Not signed in');
    row.state = 'sending';
    begin(row, 'send');
    let at = Date.now();
    const sent = (bytes: number, pieces: number) => {
      const now = Date.now();
      this.pace.sentPieces += pieces - row.piecesDone;
      this.pace.sendMs += now - at;
      at = now;
      row.sent = bytes;
      row.piecesDone = pieces;
    };
    const committing = () => {
      sent(row.plan.bytes, row.plan.pieces);
      end(row, 'send');
      row.state = 'checking';
      begin(row, 'check');
    };
    if (p.kind === 'wasm') {
      await uploadToStore({
        identity: id, storeCanisterId: storeId, key: row.target, bytes: p.bytes, sha256Hex: p.sha256,
        onProgress: (x) => {
          row.pieces = x.chunks;
          sent(x.sent, x.chunksDone);
        },
        onCommit: committing,
      });
    } else {
      const writing = new Set(row.plan.write);
      await uploadBundleToStore({
        identity: id, storeCanisterId: storeId, namespace: row.target,
        files: bundleFilesOf(p).filter((f) => writing.has(f.path)).map((f) => ({ ...f, contentType: contentTypeFor(f.path) })),
        deletePaths: row.plan.remove,
        onProgress: (x) => {
          row.pieces = x.calls;
          if (x.phase === 'chunks') sent(x.sent, x.callsDone);
          else if (!row.times.check) committing();
        },
      });
    }
    if (!row.times.check) committing();
    end(row, 'check');
  }

  async #readBack(row: JobRow, p: Picked, storeId: string) {
    const t0 = Date.now();
    row.state = 'reading';
    begin(row, 'readback');
    try {
      if (p.kind === 'wasm') {
        // The conductor reads the file back from the store itself and records the sha256 it found.
        const { item } = await uploadItem({ id: this.id, index: row.index, state: 'done' });
        row.storeSha = item.store_sha256 ?? '';
        if (item.state === 'failed') return this.#fail(row, 'readback', item.error || 'the store holds another file', false);
      } else {
        // A bundle is many files: list them here, with queries, and hash them as the conductor would (its
        // .casals-* files, the manifest and the asset properties, are outside the bundle hash).
        const have: Record<string, string> = {};
        let properties = '';
        for (const f of await storeFiles(storeId, storeKey(row.target, ''), get(identity) ?? undefined)) {
          const path = pathUnderNamespace(f.key, row.target);
          if (path === PROPERTIES_FILE) properties = f.sha256;
          if (path && !path.startsWith('.casals-')) have[path] = f.sha256;
        }
        if (p.properties && properties !== p.properties.sha256) {
          return this.#fail(row, 'readback', `the store's ${PROPERTIES_FILE} under ${row.target} is not the one sent: the frontend's asset headers would differ`);
        }
        row.storeSha = await bundleHash(have);
        row.files = Object.keys(have).length;
        if (row.storeSha !== row.sha256) {
          return this.#fail(row, 'readback', `the store's ${row.files} files under ${row.target} hash to ${row.storeSha.slice(0, 12)}…, not ${row.sha256.slice(0, 12)}…`);
        }
        await uploadItem({ id: this.id, index: row.index, state: 'done', store_sha256: row.storeSha, files: row.files });
      }
      end(row, 'readback');
      if (row.pin && p.kind === 'wasm') await this.#pin(row, p);
      if ((row.state as RowState) !== 'failed') row.state = 'done';
    } catch (e) {
      this.#fail(row, 'readback', reason(e));
    } finally {
      this.pace.overheadMs += Date.now() - t0 + ((row.times.check?.end ?? 0) - (row.times.check?.start ?? 0));
      this.pace.finished += 1;
    }
  }

  async #pin(row: JobRow, p: Picked & { kind: 'wasm' }) {
    const was = row.state;
    row.state = 'pinning';
    begin(row, 'pin');
    try {
      const key = catalogKey(p);
      await wasmAuthorize({
        key, path: row.target, sha256: p.sha256, kind: p.canisterKind, type: p.wasmType,
        memory_keep: p.memoryKeep === 'true' || (!p.memoryKeep && upgradeMemoryKeepForWasm({ key, wasm_type: p.wasmType })) ? 'true' : '',
      });
      end(row, 'pin');
      row.pinned = true;
      row.state = was === 'skipped' ? 'skipped' : 'done';
    } catch (e) {
      this.#fail(row, 'pin', reason(e), false);
    }
  }

  #fail(row: JobRow, step: string, why: string, report = true) {
    end(row, step);
    row.failedStep = step;
    row.error = why;
    row.state = 'failed';
    if (report) this.#report(row, 'failed', why);
  }

  /** Tell the conductor, without waiting: the record is for whoever opens the link, not for the sending. */
  #report(row: JobRow, state: 'sending' | 'failed' | 'skipped', error?: string) {
    this.#said = Date.now();
    void uploadItem({ id: this.id, index: row.index, state, ...(error ? { error } : {}) }).catch(() => {});
  }
}

function begin(row: JobRow, step: string) {
  row.times[step] = { start: Date.now() };
}

function end(row: JobRow, step: string) {
  const t = row.times[step];
  if (t && t.end === undefined) t.end = Date.now();
}

function hash(p: Picked): string {
  return p.kind === 'wasm' ? p.sha256 : p.hash;
}

function reason(e: unknown): string {
  const text = e instanceof Error ? e.message : String(e);
  if (/has no (update|query) method/i.test(text)) return 'this Casals is older than this page: its conductor has to be upgraded first';
  return text;
}

function holdTab(e: BeforeUnloadEvent) {
  e.preventDefault();
}

let current = $state<UploadJob | null>(null);

/** The upload this tab sends or sent last, if any. */
export function currentUpload(): UploadJob | null {
  return current;
}

export async function startUpload(picked: Picked[], plans: Comparison[], opts: { pin: boolean; resume?: { id: number; indexes: number[] } }): Promise<number> {
  if (current && current.phase !== 'done') throw new Error('This tab is still sending an upload; wait for it to end.');
  const job = new UploadJob();
  current = job;
  try {
    return await job.start(picked, plans, opts);
  } catch (e) {
    current = null;
    throw new Error(reason(e));
  }
}
