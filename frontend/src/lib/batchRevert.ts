// The Orchestra page's toolbar Revert, planned before it asks: each selected canister's snapshot, read again from the
// conductor, with its id and time, and the canisters that cannot be reverted this way with the reason. Pure: unit-
// tested with node:test.

import type { CanisterSnapshots } from './api.ts';

export interface RevertTarget {
  canister: string;
  snapshot_id: string;
  taken_at: number;
  label: string;
}

export interface RevertPlan {
  go: RevertTarget[];
  skip: { canister: string; why: string }[];
}

/** Typed to revert more than one canister at once. */
export const REVERT_WORD = 'REVERT';

/**
 * `rows`: the selected canisters and the snapshot the list shows for each (the last one taken through Casals).
 * `listings`: each one's snapshots as the conductor answers now, or the error it gave.
 */
export function revertPlan(rows: { name: string; snapshot: string }[], listings: Record<string, CanisterSnapshots | Error>): RevertPlan {
  const plan: RevertPlan = { go: [], skip: [] };
  for (const { name, snapshot } of rows) {
    const listing = listings[name];
    if (!listing || listing instanceof Error) {
      plan.skip.push({ canister: name, why: `its snapshots could not be read${listing ? `: ${listing.message}` : ''}` });
    } else if (listing.via !== 'conductor') {
      plan.skip.push({ canister: name, why: `its baton reverts it: use Revert on one of its snapshots` });
    } else {
      const snap = listing.snapshots.find((s) => s.id === snapshot);
      if (!snapshot || !snap) plan.skip.push({ canister: name, why: 'the snapshot the list shows is no longer there' });
      else plan.go.push({ canister: name, snapshot_id: snap.id, taken_at: snap.taken_at, label: snap.label });
    }
  }
  return plan;
}

/** One line per canister: what is loaded, and what is not reverted. */
export function revertLines(plan: RevertPlan, when: (ns: number) => string): string[] {
  return [
    ...plan.go.map((t) => `${t.canister}: snapshot ${t.snapshot_id} from ${when(t.taken_at)}${t.label ? ` (${t.label})` : ''}`),
    ...plan.skip.map((s) => `${s.canister}: not reverted, ${s.why}`),
  ];
}
