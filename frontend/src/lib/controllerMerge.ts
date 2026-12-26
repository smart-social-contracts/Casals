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

export interface LiveRead {
  n: number;
  target: string;
}

/**
 * The reads of a canister's live controller list, one after another as the proposer changes canister or action. A
 * read's answer counts only while it is the newest read and its canister is still the one selected: an answer for the
 * canister selected before is dropped.
 */
export class LiveReads {
  #newest = 0;

  begin(target: string): LiveRead {
    this.#newest += 1;
    return { n: this.#newest, target };
  }

  /** No read under way counts any more (the form closed, or the action needs no list). */
  drop(): void {
    this.#newest += 1;
  }

  counts(read: LiveRead, selected: string): boolean {
    return read.n === this.#newest && read.target === selected;
  }
}

/**
 * What the "Set controllers" box holds: the selected canister's list as the Internet Computer reports it, once that
 * read returns, or nothing. Never Casals' record, and never another canister's list.
 */
export function setBoxText(live: string[] | null): string {
  return live && live.length ? live.join('\n') : '';
}

/** What a proposal's controller list changes against `before` (the list read just now), for the review before sending. */
export function listChange(before: string[], after: string[]): { added: string[]; removed: string[] } {
  return {
    added: after.filter((p) => !before.includes(p)),
    removed: before.filter((p) => !after.includes(p)),
  };
}
