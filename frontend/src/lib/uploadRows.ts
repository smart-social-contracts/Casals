// How an upload page shows each artifact: from the live job in this tab, or from the conductor's record when the
// page that sent it is elsewhere or closed.

import type { UploadItem } from './api';
import type { JobRow, RowState } from './uploadJob.svelte';
import { duration, SLOW_AFTER_SECS, stepSeconds, stepState, type StepRow } from './uploadSteps';
import { formatBytes } from './wasmStorePath';

export interface RowView {
  key: string;
  name: string;
  kind: 'wasm' | 'bundle';
  target: string;
  size: number;
  state: RowState;
  /** One line: where it is now, or how it ended. */
  line: string;
  /** 0-100 while it sends. */
  progress?: number;
  seconds: number | null;
  steps?: StepRow[];
}

const short = (sha: string) => `${sha.slice(0, 12)}…`;

function planLine(r: JobRow): string {
  if (r.plan.status === 'same') return 'Already in the store with the same sha256: nothing to send.';
  if (r.kind === 'wasm') {
    return r.plan.status === 'changes' ? 'Waits its turn. It replaces another file at this path.' : 'Waits its turn.';
  }
  const { write, remove, unchanged } = r.plan;
  return `Waits its turn: ${write.length} file${write.length === 1 ? '' : 's'} to write, ${unchanged} unchanged, ${remove.length} to remove.`;
}

function liveLine(r: JobRow): string {
  const sent = `${formatBytes(Math.min(r.sent, r.plan.bytes))} of ${formatBytes(r.plan.bytes)}`;
  switch (r.state) {
    case 'waiting':
      return planLine(r);
    case 'sending':
      return r.kind === 'wasm'
        ? `Sending piece ${Math.min(r.piecesDone + 1, r.pieces || 1)} of ${r.pieces || '…'}: ${sent}`
        : `Sending ${r.plan.write.length} changed files: ${sent}`;
    case 'checking':
      return r.kind === 'wasm' ? 'The store checks its sha256…' : `The store checks and saves ${r.plan.write.length} files in one go…`;
    case 'reading':
      return r.kind === 'wasm' ? 'Casals reads the saved file back…' : `Reading back the files under ${r.target}…`;
    case 'pinning':
      return `Pinning ${r.name} in the catalog…`;
    case 'done':
      return r.kind === 'wasm'
        ? `In the store with sha256 ${short(r.storeSha || r.sha256)}, the same file${r.pinned ? '. Pinned.' : r.pin ? '.' : '. Not pinned.'}`
        : `In the store: ${r.files} files, bundle ${short(r.storeSha)}. Deploy it from Orchestra to serve it.`;
    case 'skipped':
      return `Already in the store with the same sha256: nothing to send${r.pinned ? '. Pinned.' : '.'}`;
    case 'failed':
      return r.error;
    default:
      return 'Not sent.';
  }
}

const WAITING_ON: Partial<Record<RowState, string>> = { checking: 'check', reading: 'readback', pinning: 'pin' };

/** A step that waits on a call for long: say that is normal, and that nothing is lost meanwhile. */
function slow(r: JobRow, now: number): string {
  const step = WAITING_ON[r.state];
  const secs = step ? stepSeconds(r.times, now, step) : null;
  return secs !== null && secs >= SLOW_AFTER_SECS ? ' Still waiting for the Internet Computer: a call can take a minute when the network is busy.' : '';
}

export function liveRow(r: JobRow, now: number): RowView {
  const started = r.times.send?.start;
  const ended = r.times.pin?.end ?? r.times.readback?.end ?? r.times.check?.end;
  const finished = ['done', 'failed', 'skipped', 'stopped'].includes(r.state);
  return {
    key: `${r.index}`, name: r.name, kind: r.kind, target: r.target, size: r.size, state: r.state, line: liveLine(r) + slow(r, now),
    progress: r.state === 'sending' && r.plan.bytes ? Math.round((Math.min(r.sent, r.plan.bytes) / r.plan.bytes) * 100) : undefined,
    seconds: started ? Math.max(0, Math.round(((finished ? (ended ?? now) : now) - started) / 1000)) : null,
    steps: steps(r, now),
  };
}

function steps(r: JobRow, now: number): StepRow[] {
  const row = (id: string, label: string, detail: string, extra: Partial<StepRow> = {}): StepRow => {
    const state = stepState(r.times, r.failedStep, id);
    return { id, label, detail: state === 'failed' ? r.error : detail, state, seconds: stepSeconds(r.times, now, id), ...extra };
  };
  const skipped = r.state === 'skipped';
  const out: StepRow[] = [
    row('hash', 'Check it in your browser', r.kind === 'wasm'
      ? `${formatBytes(r.size)}${r.packedSize ? ` (unpacked from ${formatBytes(r.packedSize)})` : ''}, sha256 ${short(r.sha256)}`
      : `${formatBytes(r.size)}, bundle sha256 ${short(r.sha256)}`),
  ];
  if (skipped) {
    out.push({ id: 'send', label: 'Send it', detail: 'Not needed: the store already holds exactly this.', state: 'done', seconds: null });
  } else {
    out.push(
      row('send', r.kind === 'wasm' ? (r.pieces === 1 ? 'Send it in one piece' : `Send it in ${r.pieces || '…'} pieces`) : `Send ${r.plan.write.length} changed files, remove ${r.plan.remove.length}`,
        r.times.send ? `${formatBytes(Math.min(r.sent, r.plan.bytes))} of ${formatBytes(r.plan.bytes)}` : 'Straight from this browser to the store.',
        { progress: r.plan.bytes ? Math.round((Math.min(r.sent, r.plan.bytes) / r.plan.bytes) * 100) : 0 }),
      row('check', 'The store checks it', r.kind === 'wasm'
        ? `It computes the sha256 of what it received and keeps the file only if that is ${short(r.sha256)}`
        : 'It checks each file\'s sha256 and saves them all in one commit, or none.'),
      row('readback', r.kind === 'wasm' ? 'Casals reads the saved file back' : 'Read back the bundle', r.storeSha
        ? `The store holds sha256 ${short(r.storeSha)}${r.kind === 'bundle' ? ` over ${r.files} files` : ''}`
        : r.kind === 'wasm' ? 'The conductor asks the store for the sha256 it kept and records it.' : 'Lists the files under the namespace and hashes them as the conductor would.'),
    );
  }
  if (r.pin) {
    out.push(row('pin', `Pin ${r.name} so canisters may run it`, r.pinned ? 'In the catalog. Nothing runs it until someone deploys it.' : 'Records it in the catalog with this sha256. Nothing is deployed by this.'));
  }
  return out;
}

const RECORD_LINE: Record<string, (it: UploadItem) => string> = {
  waiting: () => 'Not sent yet.',
  sending: () => 'Being sent.',
  done: (it) => it.kind === 'wasm'
    ? `In the store with sha256 ${short(it.store_sha256 || it.sha256)}, read back by the conductor.`
    : `In the store: ${it.files ?? 0} files, bundle ${short(it.store_sha256 || it.sha256)}.`,
  skipped: () => 'Already in the store with the same sha256: nothing was sent.',
  failed: (it) => it.error || 'Failed.',
  stopped: () => 'Not sent: the page that sent this upload closed first.',
};

export function recordRow(it: UploadItem, index: number): RowView {
  return {
    key: `${index}`, name: it.name, kind: it.kind, target: it.target, size: it.size, state: it.state,
    line: (RECORD_LINE[it.state] ?? RECORD_LINE.waiting)(it), seconds: null,
  };
}

export { duration };
