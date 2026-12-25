import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { collectPages, isMissingMethod, leftOutOfListing, listChoices, listWithFallback, type Page } from './committeePaging.ts';

/** A committee holding proposals 0..total-1, whose pages end early after `perPage` (large proposals fill them). */
function committee(total: number, perPage: number) {
  const calls: Array<bigint | null> = [];
  const fetchPage = async (before: bigint | null): Promise<Page<number>> => {
    calls.push(before);
    const top = before === null ? total : Number(before);
    const items: number[] = [];
    for (let id = top - 1; id >= 0 && items.length < perPage; id--) items.push(id);
    const last = items[items.length - 1];
    return { items, next: last !== undefined && last > 0 ? BigInt(last) : null };
  };
  return { fetchPage, calls };
}

describe('the committee list follows next', () => {
  it('a page that ends early is followed until the list has what it shows', async () => {
    const c = committee(250, 7);
    const got = await collectPages(c.fetchPage, 100);
    assert.equal(got.length, 100);
    assert.deepEqual(got.slice(0, 3), [249, 248, 247]);
    assert.equal(got[99], 150);
    assert.equal(c.calls.length, 15);
    assert.equal(c.calls[1], 243n);
  });

  it('stops at the oldest proposal', async () => {
    const got = await collectPages(committee(12, 5).fetchPage, 100);
    assert.deepEqual(got, [11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1, 0]);
  });

  it('stops on a page that makes no progress instead of looping', async () => {
    let n = 0;
    const got = await collectPages(async () => { n++; return { items: [1], next: 5n }; }, 100);
    assert.equal(n, 2);
    assert.deepEqual(got, [1, 1]);
  });

  it('a committee without the paged call is read with the old one', async () => {
    const got = await listWithFallback(
      async () => { throw new Error('Canister abc has no query method \'list_proposals_page\''); },
      async () => [3, 2, 1],
    );
    assert.deepEqual(got, [3, 2, 1]);
    await assert.rejects(listWithFallback(async () => { throw new Error('unauthorized: proposals and events are readable by signers and controllers only'); }, async () => []), /unauthorized/);
    assert.equal(isMissingMethod(new Error('IC0536: Canister has no update method \'x\'')), true);
  });

  it('a proposal listed without its contents is recognised by its result', () => {
    assert.equal(leftOutOfListing('left out of this listing: this proposal takes about 2100000 bytes, more than a reply holds; its module, arguments and texts are not shown here'), true);
    assert.equal(leftOutOfListing('the call ran'), false);
    assert.equal(leftOutOfListing(''), false);
  });
});

describe('deciding from the committee list', () => {
  it('a signer approves only on the proposal\'s own page; the list links there, and may reject', () => {
    assert.deepEqual(listChoices({ approvals: ['other'] }, 'me', true), { review: true, approved: false, reject: true });
    assert.deepEqual(listChoices({ approvals: ['me'] }, 'me', true), { review: false, approved: true, reject: true });
    assert.deepEqual(listChoices({ approvals: [] }, 'me', false), { review: false, approved: false, reject: false });
  });
});
