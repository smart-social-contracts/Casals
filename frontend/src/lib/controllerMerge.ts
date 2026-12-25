/**
 * The controller list a committee's Add / Remove controllers proposal is merged against. The proposal replaces the
 * whole list (SetCanisterControllers), so the base must be the canister's own list as the Internet Computer reports
 * it now. Casals' record can be out of date (a committee change of controllers is not reported back to it), so it is
 * never used as the base: without a live list, only a list the proposer pastes is.
 * Pure: node:test imports it directly.
 */

export function parsePrincipalLines(text: string): string[] {
  return [...new Set(text.split(/[\n,]+/).map((s) => s.trim()).filter(Boolean))];
}

/**
 * `live`: the list read from the Internet Computer just now (null when it could not be read). `pasted`: the list the
 * proposer typed in. Throws when there is neither.
 */
export function controllersToMergeAgainst(live: string[] | null, pasted: string): string[] {
  if (live && live.length) return live;
  const typed = parsePrincipalLines(pasted);
  if (typed.length) return typed;
  throw new Error('Could not read the canister\'s current controllers from the Internet Computer. Paste them in "Current controllers", or use Set controllers.');
}
