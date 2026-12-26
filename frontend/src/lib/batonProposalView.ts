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
