/**
 * Display helpers for a Baton proposal page.
 * Pure: no agent or canister calls, so node:test can import it directly.
 */

import { batonActionView, batonKindOf } from './batonActionViews.ts';

export interface BatonActionView {
  action_id?: string;
  action_type?: string;
  status?: string;
  approval_path?: string;
  affected_canisters?: string[];
  payload?: unknown;
}

/** A read of the Casals records a proposal is compared with (its canisters, its catalog). */
export type RecordsRead = 'reading' | 'read' | 'failed';

/** Approving waits until every read has settled, read or failed: a click never comes before the comparison does. */
export function comparisonSettled(...reads: RecordsRead[]): boolean {
  return reads.every((r) => r === 'read' || r === 'failed');
}

/** What the page says beside Approve about the comparison: '' once both records were read. */
export function comparisonLine(canisters: RecordsRead, catalog: RecordsRead): string {
  if (!comparisonSettled(canisters, catalog)) return 'Reading Casals\' records to compare this proposal with them…';
  const failed = [canisters === 'failed' ? 'its canisters' : '', catalog === 'failed' ? 'its catalog' : ''].filter(Boolean);
  return failed.length
    ? `Casals' records of ${failed.join(' and ')} could not be read: this proposal is shown in full, but not compared with them.`
    : '';
}

/**
 * The action id a proposal's URL names: SvelteKit has already decoded the path segment once, as batonProposalPath
 * encoded it once. Taken as it is (not decoded again, not trimmed): `x-%41` is the action `x-%41`, never `x-A`.
 */
export function actionIdOfParam(param: string | undefined): string {
  return param ?? '';
}

const BATON_WASM = 'orchestration-baton@';

/**
 * Where Casals records the canister a Baton page was opened on: its stand, and that stand's own Baton, the one the
 * conductor acts on for the stand (src/batons.py baton_of: the stand's first Baton row; the page's rows come in the
 * conductor's row order). `own` is true only when the page's canister is that Baton.
 */
export function batonStanding(
  rows: ReadonlyArray<{ canister_id: string; stand: string; wasm: string }>,
  canisterId: string,
): { stand: string; standBaton: string; own: boolean } {
  const row = rows.find((c) => c.canister_id === canisterId);
  if (!row) return { stand: '', standBaton: '', own: false };
  const standBaton = rows.find((c) => c.stand === row.stand && c.wasm.startsWith(BATON_WASM))?.canister_id ?? '';
  return { stand: row.stand, standBaton, own: !!standBaton && standBaton === canisterId };
}

/** What a Baton page says when its canister is not the Baton Casals records for a stand; '' when it is. */
export function batonStandingLine(standing: { stand: string; standBaton: string; own: boolean }, canisterId: string): string {
  if (standing.own) return '';
  if (!standing.stand) {
    return `Casals does not record ${canisterId} as a stand's Baton: what this page shows comes from that canister alone, and no stand's release is acted on from here.`;
  }
  return standing.standBaton
    ? `${canisterId} is in stand ${standing.stand}, but the stand's Baton is ${standing.standBaton}: what this page shows is not that stand's, and its release is not acted on from here.`
    : `${canisterId} is in stand ${standing.stand}, which has no Baton in Casals' records: no release of it is acted on from here.`;
}

/** What a committee page says when it was opened on a canister other than the orchestra's committee; '' when not. */
export function committeeStandingLine(opened: string, orchestraCommittee: string | null): string {
  const id = opened.trim();
  if (!id || orchestraCommittee === null) return '';
  const own = orchestraCommittee.trim();
  if (id === own) return '';
  return own
    ? `${id} is not this orchestra's platform committee (${own}): what this page shows comes from that canister alone.`
    : `This orchestra has no platform committee: what this page shows comes from ${id} alone.`;
}

/** `/baton/proposal/<actionId>?id=<baton canister>`. The canister query selects which stand Baton. */
export function batonProposalPath(actionId: string, canisterId?: string): string {
  const id = encodeURIComponent(actionId);
  const cid = (canisterId ?? '').trim();
  return cid ? `/baton/proposal/${id}?id=${encodeURIComponent(cid)}` : `/baton/proposal/${id}`;
}

export function batonPagePath(canisterId?: string): string {
  const cid = (canisterId ?? '').trim();
  return cid ? `/baton?id=${encodeURIComponent(cid)}` : '/baton';
}

export function batonStatusClass(status?: string): string {
  if (!status) return 'badge-neutral';
  if (status === 'COMPLETE') return 'badge-ok';
  if (status.startsWith('FAILED') || status.startsWith('REJECTED') || status === 'NEEDS_ATTENTION') return 'badge-err';
  if (status === 'ROLLED_BACK' || status === 'MAINTENANCE') return 'badge-warn';
  if (status.includes('AWAIT') || status === 'BAKING' || status === 'PENDING' || status === 'FINALIZING') return 'badge-warn';
  return 'badge-neutral';
}

/** The list's one-line name of an action: the approval view's summary (batonActionViews.ts). */
export function batonActionSummary(action: BatonActionView): string {
  return batonActionView(action).summary;
}

/** The kind the Baton runs the action as (a record without `action_type` runs as a managed upgrade). */
export function batonActionKind(action: BatonActionView): string {
  return batonKindOf(action);
}

export function batonActionBlurb(action: BatonActionView): string {
  return batonActionView(action).blurb;
}

export function batonBakeWindowSeconds(action: BatonActionView): number | null {
  const payload = asRecord(action.payload);
  const raw = payload?.bake_window_seconds;
  if (typeof raw === 'number' && Number.isFinite(raw)) return raw;
  if (typeof raw === 'string' && raw.trim() && Number.isFinite(Number(raw))) return Number(raw);
  return null;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  return value as Record<string, unknown>;
}
