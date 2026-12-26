<script lang="ts">
  import { goto } from '$app/navigation';
  import { page } from '$app/stores';
  import { get } from 'svelte/store';
  import { backendCanisterId, candidUiUrl, orchestraGet } from '$lib/api';
  import { resolveMultisigCanisterId } from '$lib/resolveMultisigId';
  import {
    multisigLoadSnapshot,
    multisigReject,
    actionSummary,
    type MultisigEvent,
    type MultisigProposal,
  } from '$lib/multisigClient';
  import { isSignInRequired, proposalPagePath, proposalStatusClass } from '$lib/multisigProposalView';
  import { committeeStandingLine } from '$lib/batonProposalView';
  import { identity, isAuthenticated, principal, loginInternetIdentity } from '$lib/auth';
  import { toasts } from '$lib/stores/toast';
  import MultisigProposeForm from '$lib/components/MultisigProposeForm.svelte';
  import { leftOutOfListing, listChoices } from '$lib/committeePaging';
  import GovernanceMapCard from '$lib/components/GovernanceMapCard.svelte';
  import GovernanceReferenceList from '$lib/components/GovernanceReferenceList.svelte';
  import { describeMultisigSignerStatus, MULTISIG_PROPOSAL_REFERENCE } from '$lib/governanceUx';

  let canisterId = $state('');
  let loading = $state(true);
  let error = $state('');
  let noCommittee = $state(false);
  let signInRequired = $state(false);
  let restricted = $state(false);
  let signers = $state<string[]>([]);
  let threshold = $state(0);
  let proposals = $state<MultisigProposal[]>([]);
  let events = $state<MultisigEvent[]>([]);
  let busyProposal = $state<string | null>(null);

  const pending = $derived(proposals.filter((p) => p.status === 'pending'));
  /** The caller's own pending, unexpired proposals: the committee takes at most 20 at a time from one signer. */
  const openByMe = $derived(pending.filter((p) => p.proposed_by === $principal && p.expires_at > BigInt(Date.now()) * 1_000_000n).length);
  const history = $derived(proposals.filter((p) => p.status !== 'pending'));
  const isSigner = $derived($isAuthenticated && signers.includes($principal));
  const signerStatus = $derived(describeMultisigSignerStatus($principal, signers, threshold));

  function fmtNs(ns: bigint): string {
    const ms = Number(ns / 1_000_000n);
    return Number.isFinite(ms) ? new Date(ms).toLocaleString() : '—';
  }

  const committeeQuery = $derived($page.url.searchParams.get('id') ?? '');

  function failureDetail(p: MultisigProposal): string {
    if (p.status !== 'failed') return '';
    if (p.result) return p.result;
    let best: MultisigEvent | null = null;
    let bestDelta: bigint | null = null;
    for (const e of events) {
      if (e.kind !== 'execute_failed') continue;
      if (e.at < p.created_at) continue;
      const delta = e.at - p.created_at;
      if (bestDelta === null || delta < bestDelta) {
        bestDelta = delta;
        best = e;
      }
    }
    return best?.detail ?? '';
  }

  let loadToken = 0;

  async function load(query: string = committeeQuery) {
    const token = ++loadToken;
    loading = true;
    error = '';
    noCommittee = false;
    signInRequired = false;
    try {
      const id = await resolveMultisigCanisterId(query);
      if (token !== loadToken) return;
      canisterId = id;
      if (!id) {
        noCommittee = true;
        return;
      }
      const snap = await multisigLoadSnapshot(id);
      if (token !== loadToken) return;
      signers = snap.signers.signers;
      threshold = snap.signers.threshold;
      proposals = snap.proposals;
      events = snap.events;
      restricted = snap.restricted;
    } catch (e: unknown) {
      if (token !== loadToken) return;
      if (isSignInRequired(e)) {
        canisterId = '';
        signInRequired = true;
      } else error = e instanceof Error ? e.message : String(e);
    } finally {
      if (token === loadToken) loading = false;
    }
  }

  async function reject(proposalId: bigint) {
    const id = get(identity);
    if (!id || !canisterId) return;
    const key = proposalId.toString();
    busyProposal = key;
    try {
      await multisigReject(canisterId, proposalId, id);
      toasts.success('Rejected');
      await load();
    } catch (e: unknown) {
      toasts.error(e instanceof Error ? e.message : String(e));
    } finally {
      busyProposal = null;
    }
  }

  // What the committee answers depends on who asks, so signing in or out reloads.
  $effect(() => {
    void $principal;
    void load(committeeQuery);
  });

  // The orchestra's own committee, to say when ?id= opened another canister (null until read; unread says nothing).
  let orchestraCommittee = $state<string | null>(null);
  const standingLine = $derived(committeeStandingLine(committeeQuery, orchestraCommittee));
  $effect(() => {
    if (!committeeQuery) return;
    void orchestraGet().then((o) => { orchestraCommittee = o.multisig_id ?? ''; }).catch(() => {});
  });
</script>

<svelte:head>
  <title>Platform committee · Casals</title>
</svelte:head>

<div class="space-y-6 animate-fade-in">
  <header class="flex flex-wrap items-start justify-between gap-3">
    <div class="space-y-2">
      <h1 class="text-2xl font-bold text-primary-900">Platform committee</h1>
      <p class="text-sm text-primary-500 max-w-2xl">
        On-chain multisig acting as IC controller for structural platform actions (controllers, destroy, Baton admin).
        Separate from <a href="/commanders" class="underline">operator access</a> on Casals.
      </p>
      {#if !loading && !error && !noCommittee && !signInRequired}
        <p class="text-xs text-primary-600 border border-primary-100 bg-primary-50 rounded-lg px-3 py-2">
          {#if $isAuthenticated}
            <span class="font-medium">Your status:</span> {signerStatus}
          {:else}
            Sign in to propose or approve committee actions.
          {/if}
        </p>
      {/if}
      {#if !loading && !error && !noCommittee && !signInRequired}
        <p class="text-sm text-primary-500">
          {threshold}-of-{signers.length} threshold
          {#if pending.length}
            · {pending.length} pending
          {/if}
        </p>
      {/if}
    </div>
    <div class="flex flex-wrap items-center gap-2">
      <button class="btn-ghost btn-sm" type="button" disabled={loading} onclick={() => load()}>
        Refresh
      </button>
      {#if canisterId}
        <a href={candidUiUrl(canisterId)} target="_blank" rel="noopener noreferrer" class="btn-ghost btn-sm">
          Candid
        </a>
      {/if}
      {#if !$isAuthenticated}
        <button class="btn-primary btn-sm" type="button" onclick={() => loginInternetIdentity()}>
          Login
        </button>
      {/if}
    </div>
  </header>

  {#if canisterId}
    <p class="font-mono text-xs text-primary-400 break-all">{canisterId}</p>
  {/if}

  {#if standingLine}
    <p class="rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900 break-words" role="alert">{standingLine}</p>
  {/if}

  {#if loading}
    <p class="text-sm text-primary-400">Loading…</p>
  {:else if noCommittee}
    <div class="text-sm text-primary-600 border border-[var(--color-border-primary)] bg-primary-50 rounded-lg px-4 py-3 space-y-1">
      <p class="font-medium text-primary-800">This orchestra has no platform committee.</p>
      <p class="text-xs text-primary-500">
        None of its stands runs an <span class="font-mono">orchestration-multisig</span> canister, so structural actions
        (controllers, destroy, Baton admin) are taken directly by the Casals controllers. To govern them by proposal,
        declare a multisig stand in the sheet and reference it as <span class="font-mono">$multisig</span> in the
        controllers of the canisters it should guard — the <span class="font-mono">governed</span> e2e orchestra is the template.
      </p>
    </div>
  {:else if signInRequired}
    <p class="text-sm text-primary-600">Sign in to see this orchestra's platform committee.</p>
  {:else if error}
    <p class="text-sm text-red-700">{error}</p>
  {:else}
    {#if $isAuthenticated && !isSigner}
      <p class="text-xs text-amber-700 border border-amber-200 bg-amber-50 rounded-lg px-3 py-2">
        Signed in, but your principal is not a committee signer. Operator access on Casals is configured separately.
      </p>
    {/if}

    {#if signers.length}
      <section class="space-y-2">
        <h2 class="text-xs font-semibold uppercase tracking-wide text-primary-400">Signers</h2>
        <ul class="space-y-1">
          {#each signers as s (s)}
            <li class="font-mono text-xs text-primary-700 break-all flex items-center gap-2">
              <span class="truncate">{s}</span>
              {#if $isAuthenticated && s === $principal}
                <span class="text-emerald-700 shrink-0">you</span>
              {/if}
            </li>
          {/each}
        </ul>
      </section>
    {/if}

    {#if restricted}
      <section class="space-y-2">
        <h2 class="text-sm font-medium text-primary-900">Proposals</h2>
        <p class="text-sm text-primary-500">Proposals are private: only the committee's signers and controllers can read them.</p>
      </section>
    {:else}
      <section class="space-y-3">
        <div class="flex items-center justify-between gap-2">
          <h2 class="text-sm font-medium text-primary-900">Pending</h2>
          {#if isSigner}
            <MultisigProposeForm
              {canisterId}
              compact
              openProposalsByMe={openByMe}
              onsuccess={async (proposalId) => {
                toasts.success('Proposal submitted');
                await goto(proposalPagePath(proposalId, committeeQuery));
              }}
            />
          {/if}
        </div>

        {#if pending.length === 0}
          <p class="text-sm text-primary-400">No pending proposals.</p>
        {:else}
          <ul class="space-y-2">
            {#each pending as p (p.id.toString())}
              {@const pid = p.id.toString()}
              {@const choices = listChoices(p, $principal, isSigner)}
              <li class="rounded-lg border border-[var(--color-border-primary)] bg-white p-3 space-y-2">
                <div class="flex flex-wrap items-start justify-between gap-2">
                  <a href={proposalPagePath(p.id, committeeQuery)} class="min-w-0 group">
                    <p class="text-sm font-medium text-primary-800 group-hover:underline">{actionSummary(p.action, { conductorId: backendCanisterId() })}</p>
                    <p class="text-xs text-primary-400 mt-0.5">
                      #{p.id.toString()} · {p.approvals.length}/{threshold} · expires {fmtNs(p.expires_at)}
                    </p>
                    {#if leftOutOfListing(p.result)}
                      <p class="text-xs text-amber-800 mt-1">Too large for the list: its module, arguments and texts are not shown here. Open it to read it whole before deciding.</p>
                    {/if}
                  </a>
                  {#if isSigner}
                    <!-- Approving happens on the proposal's page, where every field of the action is shown. -->
                    <div class="flex gap-2 shrink-0">
                      {#if choices.review}
                        <a class="btn-primary btn-sm" href={proposalPagePath(p.id, committeeQuery)}>Review to approve</a>
                      {:else if choices.approved}
                        <span class="btn-ghost btn-sm pointer-events-none text-emerald-700">Approved</span>
                      {/if}
                      <button
                        class="btn-ghost btn-sm"
                        type="button"
                        disabled={busyProposal === pid}
                        onclick={() => reject(p.id)}
                      >
                        Reject
                      </button>
                    </div>
                  {/if}
                </div>
              </li>
            {/each}
          </ul>
        {/if}
      </section>

      {#if history.length}
        <section class="space-y-2">
          <h2 class="text-sm font-medium text-primary-900">History</h2>
          <ul class="divide-y divide-[var(--color-border-primary)] rounded-lg border border-[var(--color-border-primary)] bg-white">
            {#each history as p (p.id.toString())}
              <li>
                <a href={proposalPagePath(p.id, committeeQuery)} class="block px-3 py-2 hover:bg-primary-50">
                <div class="flex flex-wrap items-center gap-2 text-sm">
                  <span class="text-xs font-mono text-primary-400">#{p.id.toString()}</span>
                  <span class="text-xs px-1.5 py-0.5 rounded {proposalStatusClass(p.status)}">{p.status}</span>
                  <span class="text-primary-700 truncate min-w-0 flex-1">{actionSummary(p.action, { conductorId: backendCanisterId() })}</span>
                  <span class="text-xs text-primary-400 shrink-0">{fmtNs(p.created_at)}</span>
                </div>
                {#if p.status === 'failed'}
                  {@const detail = failureDetail(p)}
                  {#if detail}
                    <p class="text-xs text-red-600 mt-1">{detail}</p>
                  {/if}
                {/if}
                </a>
              </li>
            {/each}
          </ul>
        </section>
      {/if}
    {/if}

    <GovernanceReferenceList
      title="Supported proposal types"
      intro="Actions the platform committee multisig can execute on-chain when quorum is met."
      entries={MULTISIG_PROPOSAL_REFERENCE}
    />
    <GovernanceMapCard compact />
  {/if}
</div>
