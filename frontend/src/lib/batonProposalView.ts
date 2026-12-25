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

/** `/baton/proposal/<actionId>?id=<baton canister>`. The canister query selects which stand Baton. */
export function batonProposalPath(actionId: string, canisterId?: string): string {
  const id = encodeURIComponent(actionId.trim());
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
