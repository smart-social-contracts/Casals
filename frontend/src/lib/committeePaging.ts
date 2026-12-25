/**
 * Listing a committee's proposals. `list_proposals_page(before, count)` gives a page newest first and the `next`
 * cursor; a page ends early (about 1.5 MB) rather than fail, so a list follows `next` until it has what it shows. A
 * committee from before the paged call answers only `list_proposals`. A proposal larger than a reply holds is listed
 * with its contents left out and its result saying so; it is read whole only on its own page.
 * Pure: node:test imports it directly.
 */

export interface Page<T> {
  items: T[];
  next: bigint | null;
}

/** Proposals the committee list shows, as the old `list_proposals` gave them: the newest 100. */
export const LIST_WANT = 100;
/** How many a page asks for; the committee may give fewer. */
export const PAGE_COUNT = 100;

/**
 * Pages newest first until `want` items or the oldest: each page's `next` is the next page's `before`. Stops on a page
 * that makes no progress (no items, or a `next` not below the last), so a misbehaving reply cannot loop.
 */
export async function collectPages<T>(fetchPage: (before: bigint | null) => Promise<Page<T>>, want: number, maxPages = 100): Promise<T[]> {
  const out: T[] = [];
  let before: bigint | null = null;
  for (let i = 0; i < maxPages && out.length < want; i++) {
    const page = await fetchPage(before);
    out.push(...page.items);
    if (page.next === null || !page.items.length || (before !== null && page.next >= before)) break;
    before = page.next;
  }
  return out.slice(0, want);
}

/** The committee has no such method: one from before the paged call. */
export function isMissingMethod(e: unknown): boolean {
  const m = e instanceof Error ? e.message : String(e);
  return /has no (query|update) method|method not found|no such method|did not find method|unknown method/i.test(m);
}

/** The list through the paged call; through the old call on a committee that does not have the paged one. */
export async function listWithFallback<T>(paged: () => Promise<T[]>, old: () => Promise<T[]>): Promise<T[]> {
  try {
    return await paged();
  } catch (e) {
    if (isMissingMethod(e)) return old();
    throw e;
  }
}

const LEFT_OUT = 'left out of this listing';

/** A proposal the listing gave without its contents (too large for one reply). */
export function leftOutOfListing(result: string | null | undefined): boolean {
  return (result ?? '').startsWith(LEFT_OUT);
}

/**
 * What a signer may do with a pending proposal on the committee list. Approving happens on the proposal's own page,
 * where every field of the action is shown: the list only links there. Rejecting may happen on the list.
 */
export function listChoices(p: { approvals: string[] }, me: string, isSigner: boolean): { review: boolean; approved: boolean; reject: boolean } {
  const approved = !!me && p.approvals.includes(me);
  return { review: isSigner && !approved, approved: isSigner && approved, reject: isSigner };
}
