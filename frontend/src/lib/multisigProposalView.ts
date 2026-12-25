/**
 * Display helpers for a platform-committee proposal page.
 * Pure: no agent or canister calls, so node:test can import it directly.
 */

import { multisigActionKind, multisigActionView, type MultisigViewContext } from './multisigActionViews.ts';

export type ProposalStatus = 'pending' | 'executing' | 'executed' | 'rejected' | 'failed' | 'expired';

export interface ProposalAuditEvent {
  at: bigint;
  kind: string;
  detail: string;
}

/** `/multisig/proposal/<id>`, keeping `?id=` when a specific committee canister was selected. */
export function proposalPagePath(proposalId: string | number | bigint, canisterId?: string): string {
  const id = encodeURIComponent(String(proposalId).trim());
  const cid = (canisterId ?? '').trim();
  return cid ? `/multisig/proposal/${id}?id=${encodeURIComponent(cid)}` : `/multisig/proposal/${id}`;
}

/** Committee list, keeping the same canister query the proposal page used. */
export function committeePagePath(canisterId?: string): string {
  const cid = (canisterId ?? '').trim();
  return cid ? `/multisig?id=${encodeURIComponent(cid)}` : '/multisig';
}

const errorText = (e: unknown): string => (e instanceof Error ? e.message : String(e));

/** The committee keeps its proposals and events from this caller (not a signer or controller). */
export function isRestrictedRead(e: unknown): boolean {
  return /unauthorized: proposals and events are readable by/i.test(errorText(e));
}

/** The conductor refused an anonymous read: the visitor has to sign in first. */
export function isSignInRequired(e: unknown): boolean {
  return /unauthorized: sign in first/i.test(errorText(e));
}

export function proposalStatusClass(status: string): string {
  if (status === 'executed') return 'text-emerald-700 bg-emerald-50';
  if (status === 'pending' || status === 'executing') return 'text-amber-800 bg-amber-50';
  if (status === 'failed') return 'text-red-700 bg-red-50';
  if (status === 'rejected') return 'text-slate-600 bg-slate-50';
  return 'text-primary-500 bg-primary-50';
}

export function actionKind(action: Record<string, unknown> | null | undefined): string {
  return multisigActionKind(action);
}

/** What the action does, in one sentence (multisigActionViews.ts). */
export function actionBlurb(action: Record<string, unknown> | null | undefined, ctx: MultisigViewContext = {}): string {
  return action ? multisigActionView(action, ctx).blurb : '';
}

/** The list's one-line name of an action. Pass the conductor's id: a content_deploy reads as a bundle deploy only when it goes there. */
export function actionSummary(action: Record<string, unknown>, ctx: MultisigViewContext = {}): string {
  return multisigActionKind(action) ? multisigActionView(action, ctx).summary : 'unknown';
}

/**
 * Audit rows that name this proposal.
 * `proposed` / `approved` / `rejected` store the id; `executed` stores `proposal <id>`.
 * Execute failures are stored on the proposal `result`, not in the event detail.
 */
export function eventsForProposal(events: ProposalAuditEvent[], proposalId: string | bigint): ProposalAuditEvent[] {
  const id = String(proposalId);
  return events
    .filter((e) => {
      if (e.kind === 'proposed' || e.kind === 'approved' || e.kind === 'rejected') return e.detail === id;
      if (e.kind === 'executed') return e.detail === `proposal ${id}` || e.detail === id;
      return false;
    })
    .sort((a, b) => (a.at < b.at ? -1 : a.at > b.at ? 1 : 0));
}
