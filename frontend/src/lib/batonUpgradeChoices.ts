/**
 * What a Baton upgrade or release form offers and starts with. Nothing is chosen for the proposer beyond what they
 * see: no canister is selected, nothing is approved or run, the Baton keeps its own bake window, and a canister is
 * offered its own family's modules only (else its type's). Only a canister Casals records no module for (an adopted
 * one) is offered the whole catalog, for the proposer to choose from: nothing is preselected for it either.
 * Pure: node:test imports it directly.
 */

import { catalogForTarget } from './wasmStorePath.ts';

/**
 * The modules offered for a canister (catalogForTarget): its family's, else its type's; none when Casals records a
 * module whose family and type the catalog has no row of; every module when Casals records no module for it.
 */
export function upgradeOptions<T extends { key: string; wasm_type?: string }>(canister: { wasm: string }, catalog: T[]): T[] {
  return catalogForTarget({ wasm_key: canister.wasm }, catalog);
}

/** Whether Casals records no module for a canister, so that the whole catalog is offered for it. */
export function noModuleRecorded(canister: { wasm: string }): boolean {
  return !canister.wasm.trim();
}

/** The module a canister starts on once it is selected: the one it runs, when it is offered; else none, to be chosen. */
export function startingUpgradeKey(canister: { wasm: string }, catalog: { key: string }[]): string {
  const current = canister.wasm.trim();
  return current && upgradeOptions(canister, catalog).some((w) => w.key === current) ? current : '';
}

/** What a new upgrade proposal starts with. */
export function upgradeFormStart(): { selected: Record<string, boolean>; autoApprove: boolean; runPipeline: boolean; bakeWindow: string } {
  return { selected: {}, autoApprove: false, runPipeline: false, bakeWindow: '' };
}

/** The bake window a proposal sends: none, so the Baton's own setting applies, unless one is typed (whole seconds). */
export function bakeWindowToSend(text: unknown): number | undefined {
  const t = text == null ? '' : String(text).trim();
  if (!t) return undefined;
  if (!/^\d+$/.test(t)) throw new Error('The bake window is a whole number of seconds (0 or more), or empty for the Baton\'s own setting');
  return Number(t);
}

/** The selected canisters "apply to all" sets `key` on: those it is offered for, and no other. */
export function canisterIdsOffered(canisters: Array<{ canister_id: string; wasm: string }>, catalog: { key: string }[], key: string): string[] {
  return canisters.filter((c) => upgradeOptions(c, catalog).some((w) => w.key === key)).map((c) => c.canister_id);
}
