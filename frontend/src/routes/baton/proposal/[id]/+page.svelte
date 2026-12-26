<script lang="ts">
  import { page } from '$app/stores';
  import { get } from 'svelte/store';
  import { batonAbort, batonReleaseSettle, batonSync, candidUiUrl, canisterSnapshots, loadView, wasmList } from '$lib/api';
  import {
    isStandRelease,
    nsToLocal,
    RELEASE_OUTCOMES,
    releaseLabel,
    releaseSteps,
  } from '$lib/standRelease';
  import { batonActionView, ACTION_SNAPSHOT_RESTORE, type BatonViewContext, type KnownSnapshot } from '$lib/batonActionViews';
  import ApprovalViewBlocks from '$lib/components/ApprovalViewBlocks.svelte';
  import { identity, isAuthenticated, principal, loginInternetIdentity } from '$lib/auth';
  import {
    batonLoadProposal,
    batonRejectAction,
    batonRunPipeline,
    batonSkipBakeAndComplete,
    batonSubmitApproval,
    type BatonActionRecord,
    type BatonCommander,
    type BatonConfig,
    type BatonPipelineProgress,
  } from '$lib/batonClient';
  import {
    actionApprovals,
    approvalResultMessage,
    batonApprovalProgressView,
    batonCanApproveAction,
    batonEligibleApprovers,
    hasRecordedApproval,
  } from '$lib/batonApproval';
  import BatonPipelineLog from '$lib/components/BatonPipelineLog.svelte';
  import {
    actionStatusLabel,
    clientLogLine,
    executeResultLine,
    formatActionTimestamp,
    isBatonTerminal,
    mergePipelineLines,
    phaseLogToLines,
    type PipelineLogLine,
  } from '$lib/batonPipelineLog';
  import {
    actionIdOfParam,
    batonActionKind,
    batonBakeWindowSeconds,
    batonPagePath,
    batonStanding,
    batonStandingLine,
    batonStatusClass,
    comparisonLine,
    comparisonSettled,
    type RecordsRead,
  } from '$lib/batonProposalView';
  import { copyText } from '$lib/clipboard';
  import CopyButton from '$lib/components/CopyButton.svelte';
  import { toasts } from '$lib/stores/toast';

  let loading = $state(true);
  let error = $state('');
  let missing = $state(false);
  // Raw, as the Baton's reply was parsed: a proxy would hide its numbers' digits from the approval view (jsonText.ts).
  let action = $state.raw<BatonActionRecord | null>(null);
  let config = $state<BatonConfig | null>(null);
  let commanders = $state<BatonCommander[]>([]);
  let busy = $state(false);
  let pipelineLines = $state<PipelineLogLine[]>([]);
  let pipelineStatus = $state('');

  const canisterId = $derived(($page.url.searchParams.get('id') ?? '').trim());
  const actionParam = $derived(actionIdOfParam($page.params.id));
  const backHref = $derived(batonPagePath(canisterId));
  let known = $state<Pick<BatonViewContext, 'canisters' | 'wasms'>>({});
  // Casals' canisters and catalog, which the view compares the action with: Approve waits for both reads to settle.
  let canistersRead = $state<RecordsRead>('reading');
  let catalogRead = $state<RecordsRead>('reading');
  const compared = $derived(comparisonSettled(canistersRead, catalogRead));
  const comparedLine = $derived(comparisonLine(canistersRead, catalogRead));
  let snapshots = $state<Record<string, KnownSnapshot[]> | undefined>(undefined);
  const approvalView = $derived(action ? batonActionView(action, {
    ...known,
    snapshots,
    config: { snapshots_keep: config?.snapshots_keep, bake_window_seconds: config?.bake_window_seconds },
  }) : null);
  const summary = $derived(approvalView?.summary ?? '');
  const kind = $derived(action ? batonActionKind(action) : '');
  const blurb = $derived(approvalView?.blurb ?? '');
  const bakeWindow = $derived(action ? batonBakeWindowSeconds(action) : null);
  const approvals = $derived(action ? actionApprovals(action) : []);
  const progress = $derived(action && config ? batonApprovalProgressView(action, config, commanders) : null);
  const eligible = $derived(config ? batonEligibleApprovers(config, commanders, progress ? {
    threshold: progress.threshold,
    eligible: progress.eligible,
    required: progress.required,
  } : undefined) : []);
  const waiting = $derived(
    eligible
      .map((c) => c.principal)
      .filter((p) => !approvals.some((a) => a.toLowerCase() === p.toLowerCase())),
  );
  const isTopCommander = $derived(
    $isAuthenticated && !!config?.top_commander && $principal.toLowerCase() === config.top_commander.toLowerCase(),
  );
  const alreadyApproved = $derived(!!action && $isAuthenticated && hasRecordedApproval(action, $principal));
  const canApprove = $derived(
    !!action && !!config && $isAuthenticated && !(action as { summary_cut?: boolean }).summary_cut
      && compared && batonCanApproveAction($principal, action, config, commanders),
  );
  const isRelease = $derived(isStandRelease(action));
  const relSteps = $derived(action && isRelease ? releaseSteps(action) : []);
  const relPayload = $derived((action?.payload ?? {}) as { maintenance?: { message?: string; duration_seconds?: number }; not_before?: number });
  const inWindow = $derived(relSteps.some((s) => s.window && s.state === 'done'));
  const releaseRunning = $derived(isRelease && !!action?.status && !isBatonTerminal(action.status) && action.status !== 'PENDING');
  // The stand's release is acted on (cancel, roll back, settle, sync) only from the page of that stand's own Baton.
  let standing = $state({ stand: '', standBaton: '', own: false });
  const standingLine = $derived(canistersRead === 'read' ? batonStandingLine(standing, canisterId) : '');
  let releaseStand = $state('');
  let recordedRelease = $state('');

  const logLines = $derived(
    pipelineLines.length
      ? pipelineLines
      : phaseLogToLines(action?.phase_log),
  );

  function you(p: string): boolean {
    return $isAuthenticated && p.toLowerCase() === $principal.toLowerCase();
  }

  function absorbPipelineProgress(progressUpdate: BatonPipelineProgress) {
    const extra = executeResultLine(progressUpdate.execute);
    pipelineLines = mergePipelineLines(
      pipelineLines,
      progressUpdate.action?.phase_log,
      extra ? [extra] : [],
    );
    pipelineStatus = actionStatusLabel(progressUpdate.action) || progressUpdate.execute.status || pipelineStatus;
  }

  async function copyLink() {
    const ok = await copyText(window.location.href);
    if (ok) toasts.success('Link copied');
    else toasts.error('Could not copy the link');
  }

  async function load(canister: string, actionId: string, token: number, quiet = false) {
    if (!quiet) {
      loading = true;
      error = '';
      missing = false;
      action = null;
      pipelineLines = [];
    }
    try {
      if (!canister) {
        error = 'This URL needs the Baton canister id (?id=…). Open the proposal from the Baton page.';
        return;
      }
      if (!actionId) {
        missing = true;
        return;
      }
      const { action: row, config: cfg, commanders: cmds } = await batonLoadProposal(canister, actionId);
      if (token !== loadToken) return;
      config = cfg;
      commanders = cmds;
      if (!row?.action_id) {
        missing = true;
        action = null;
        return;
      }
      action = row;
      if (!busy) {
        pipelineLines = phaseLogToLines(row.phase_log);
        pipelineStatus = row.status ?? '';
      }
    } catch (e: unknown) {
      if (token !== loadToken) return;
      error = e instanceof Error ? e.message : String(e);
    } finally {
      if (token === loadToken) loading = false;
    }
  }

  let loadToken = 0;
  $effect(() => {
    const canister = canisterId;
    const actionId = actionParam;
    const token = ++loadToken;
    void load(canister, actionId, token);
  });

  function reload(quiet = false) {
    const token = ++loadToken;
    return load(canisterId, actionParam, token, quiet);
  }

  $effect(() => {
    if (!releaseRunning) return;
    const timer = setInterval(() => void reload(true), 3000);
    return () => clearInterval(timer);
  });

  $effect(() => {
    if (!canisterId) return;
    canistersRead = 'reading';
    catalogRead = 'reading';
    void loadView().then((view) => {
      standing = batonStanding(view.orchestra.canisters, canisterId);
      releaseStand = standing.own ? standing.stand : '';
      recordedRelease = view.orchestra.stands.find((s) => s.name === releaseStand)?.release ?? '';
      known = { ...known, canisters: view.orchestra.canisters };
      canistersRead = 'read';
    }).catch(() => { canistersRead = 'failed'; });
    void wasmList().then((wasms) => {
      known = { ...known, wasms };
      catalogRead = 'read';
    }).catch(() => { catalogRead = 'failed'; });
  });

  // A restore loads a snapshot: its time, size and origin are part of what the approvers decide on.
  let snapshotsFor = '';
  $effect(() => {
    if (!action || action.action_type !== ACTION_SNAPSHOT_RESTORE || !known.canisters) return;
    if (snapshotsFor === action.action_id) return;
    snapshotsFor = action.action_id;
    const targets = ((action.payload as { targets?: Array<{ canister_id?: string }> })?.targets ?? [])
      .map((t) => String(t?.canister_id ?? '').trim()).filter(Boolean);
    const rows = known.canisters;
    void Promise.all(targets.map(async (cid) => {
      const name = rows.find((c) => c.canister_id === cid)?.name;
      if (!name) return [cid, undefined] as const;
      try {
        return [cid, (await canisterSnapshots(name)).snapshots] as const;
      } catch {
        return [cid, undefined] as const;
      }
    })).then((pairs) => {
      const found = Object.fromEntries(pairs.filter((p) => p[1]).map((p) => [p[0], p[1]!]));
      snapshots = Object.keys(found).length ? found : undefined;
    });
  });

  let settling = false;
  $effect(() => {
    if (!action || !isRelease || action.status !== 'COMPLETE' || !releaseStand || !$isAuthenticated || settling) return;
    if (recordedRelease === releaseLabel(action)) return;
    settling = true;
    void batonReleaseSettle(releaseStand, action.action_id).then((res) => {
      if (res.release) {
        recordedRelease = res.release;
        toasts.success(`Casals records ${releaseStand} on ${res.release}`);
      }
    }).catch((e: unknown) => toasts.error(e instanceof Error ? e.message : String(e)));
  });

  // An upgrade the baton ran on its own: Casals' rows catch up (needs canister.deploy; quiet otherwise).
  let synced = false;
  $effect(() => {
    if (!action || isRelease || action.status !== 'COMPLETE' || !releaseStand || !$isAuthenticated || synced) return;
    synced = true;
    void batonSync(releaseStand).catch(() => {});
  });

  async function abortRelease() {
    if (!action || !releaseStand) return;
    const what = inWindow ? 'Roll every member back to its snapshot?' : 'Cancel the release? Nothing has been installed yet.';
    if (!confirm(what)) return;
    busy = true;
    try {
      const res = await batonAbort(releaseStand, action.action_id);
      toasts.success(`Release ${res.status === 'ABORTED' ? 'cancelled' : res.status.toLowerCase().replace('_', ' ')}`);
      await reload(true);
    } catch (e: unknown) {
      toasts.error(e instanceof Error ? e.message : String(e));
    } finally {
      busy = false;
    }
  }

  async function approve() {
    const id = get(identity);
    if (!id || !action || !config || !compared) return;
    if (!batonCanApproveAction(id.getPrincipal().toText(), action, config, commanders)) {
      toasts.error('You cannot approve this proposal (not eligible, or you already approved)');
      return;
    }
    busy = true;
    try {
      const res = await batonSubmitApproval(canisterId, action.action_id, id);
      if (!res.ok) throw new Error(res.error || 'Approval failed');
      toasts.success(approvalResultMessage(res));
      await reload();
      if (res.status === 'APPROVED') await runPipeline();
    } catch (e: unknown) {
      toasts.error(e instanceof Error ? e.message : String(e));
    } finally {
      busy = false;
    }
  }

  async function reject() {
    const id = get(identity);
    if (!id || !action) return;
    busy = true;
    try {
      const res = await batonRejectAction(canisterId, action.action_id, id);
      if (!res.ok) throw new Error(res.error || 'Reject failed');
      toasts.success('Proposal rejected');
      await reload();
    } catch (e: unknown) {
      toasts.error(e instanceof Error ? e.message : String(e));
    } finally {
      busy = false;
    }
  }

  async function skipBake() {
    const id = get(identity);
    if (!id || !action) return;
    busy = true;
    try {
      const res = await batonSkipBakeAndComplete(canisterId, action.action_id, id);
      if (!res.ok) throw new Error(res.error || 'Could not complete proposal');
      toasts.success('Proposal marked COMPLETE');
      await reload();
    } catch (e: unknown) {
      toasts.error(e instanceof Error ? e.message : String(e));
    } finally {
      busy = false;
    }
  }

  async function runPipeline() {
    const id = get(identity);
    if (!id || !action) return;
    const actionId = action.action_id;
    busy = true;
    pipelineLines = [clientLogLine('Starting pipeline…')];
    pipelineStatus = '…';
    try {
      const final = await batonRunPipeline(canisterId, actionId, id, absorbPipelineProgress);
      if (!final.ok) throw new Error(final.error || `Stopped at ${final.status}`);
      pipelineStatus = final.status || pipelineStatus || 'COMPLETE';
      toasts.success(final.status === 'COMPLETE' ? 'Pipeline complete' : `Finished: ${final.status}`);
      await reload();
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : String(e);
      pipelineLines = mergePipelineLines(pipelineLines, undefined, [clientLogLine(msg, 'ERROR')]);
      toasts.error(msg);
    } finally {
      busy = false;
    }
  }
</script>

<svelte:head>
  <title>{summary ? `${summary} · Baton` : 'Baton proposal'} · Casals</title>
</svelte:head>

<div class="space-y-6 animate-fade-in max-w-3xl">
  <header class="flex flex-wrap items-start justify-between gap-3">
    <div class="space-y-2 min-w-0">
      <a href={backHref} class="text-xs text-primary-500 hover:text-primary-800">← Baton</a>
      {#if action}
        <div class="flex flex-wrap items-center gap-2">
          <h1 class="text-2xl font-bold text-primary-900">{summary}</h1>
          <span class="badge {batonStatusClass(action.status)}">{actionStatusLabel(action) || action.status || 'unknown'}</span>
        </div>
        <p class="text-sm text-primary-500 break-all">
          <span class="font-mono text-xs">{action.action_id}</span>
          {#if kind}
            · <span class="font-mono text-xs">{kind}</span>
          {/if}
        </p>
        {#if blurb}
          <p class="text-sm text-primary-600 max-w-2xl">{blurb}</p>
        {/if}
      {:else}
        <h1 class="text-2xl font-bold text-primary-900">Baton proposal</h1>
      {/if}
    </div>
    <div class="flex flex-wrap items-center gap-2">
      <button class="btn-ghost btn-sm" type="button" disabled={loading} onclick={() => reload()}>Refresh</button>
      <button class="btn-ghost btn-sm" type="button" onclick={() => copyLink()}>Copy link</button>
      {#if canisterId}
        <a href={candidUiUrl(canisterId)} target="_blank" rel="noopener noreferrer" class="btn-ghost btn-sm">Candid</a>
      {/if}
      {#if !$isAuthenticated}
        <button class="btn-primary btn-sm" type="button" onclick={() => loginInternetIdentity()}>Login</button>
      {/if}
    </div>
  </header>

  {#if standingLine}
    <p class="rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900 break-words" role="alert">{standingLine}</p>
  {/if}

  {#if loading}
    <p class="text-sm text-primary-400">Loading…</p>
  {:else if error}
    <p class="text-sm text-red-700">{error}</p>
  {:else if missing || !action}
    <p class="text-sm text-primary-600">
      No proposal with this id on this Baton.
      <a href={backHref} class="underline">Back to the Baton</a>
    </p>
  {:else}
    {#if action.status === 'PENDING' && config && progress}
      <section class="rounded-lg border border-[var(--color-border-primary)] bg-white p-4 space-y-3">
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div class="space-y-1">
            <h2 class="text-sm font-medium text-primary-900">
              Approval weight {progress.approvalWeight} of {progress.threshold}
              <span class="font-normal text-primary-500">· {progress.approvalCount} approval{progress.approvalCount === 1 ? '' : 's'}</span>
            </h2>
            <p class="text-xs text-primary-500">
              {progress.overridden ? 'This proposal\'s own policy' : `The Baton's ${progress.policyKind} policy`}: each approval counts its commander's weight{progress.required.length ? `; ${progress.missingRequired.length ? `still needs ${progress.missingRequired.join(', ')}` : 'every required approver approved'}` : ''}.
            </p>
            {#if comparedLine}
              <p class="text-xs {compared ? 'text-amber-800' : 'text-primary-500'}">{comparedLine}</p>
            {/if}
            {#if approvalView?.warnings.length}
              <p class="text-xs text-amber-800">Read the {approvalView.warnings.length} point{approvalView.warnings.length === 1 ? '' : 's'} flagged below before you approve.</p>
            {/if}
            {#if alreadyApproved}
              <p class="text-xs text-primary-500">You approved. Waiting on the rest of the stand.</p>
            {:else if progress.quorumMet}
              <p class="text-xs text-primary-500">Quorum is met.</p>
            {:else}
              <p class="text-xs text-primary-500">The stand still has to approve this before it can run.</p>
            {/if}
          </div>
          {#if $isAuthenticated}
            <div class="flex gap-2 shrink-0">
              <button class="btn-primary btn-sm" type="button" disabled={busy || !canApprove} onclick={approve}>
                {alreadyApproved ? 'Approved' : 'Approve'}
              </button>
              <button class="btn-ghost btn-sm" type="button" disabled={busy} onclick={reject}>Reject</button>
            </div>
          {:else}
            <p class="text-xs text-primary-500">Sign in to approve or reject.</p>
          {/if}
        </div>
      </section>
    {/if}

    {#if action.status === 'FINALIZING'}
      <section class="rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 space-y-2">
        <p class="text-sm text-amber-900">{actionStatusLabel(action) || 'Waiting out the bake window before COMPLETE'}.</p>
        <p class="text-xs text-amber-800">The WASM is already live. Approve and reject no longer apply.</p>
        {#if isTopCommander}
          <button class="btn-primary btn-sm" type="button" disabled={busy} onclick={skipBake}>
            {busy ? 'Completing…' : 'Skip bake & mark COMPLETE'}
          </button>
        {:else if $isAuthenticated}
          <p class="text-xs text-amber-800">Only the top commander can skip the bake window.</p>
        {/if}
      </section>
    {:else if isRelease}
      <section class="rounded-lg border border-[var(--color-border-primary)] bg-white p-4 space-y-3">
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div class="space-y-1 text-sm">
            {#if action.status && RELEASE_OUTCOMES[action.status]}
              <p class="text-primary-900">{RELEASE_OUTCOMES[action.status]}</p>
              {#if action.release_error}<p class="text-xs font-mono text-red-700 break-all">{action.release_error}</p>{/if}
            {:else if action.status === 'COMPLETE'}
              <p class="text-primary-900">Every member runs {releaseLabel(action)}.</p>
              {#if recordedRelease === releaseLabel(action)}<p class="text-xs text-primary-500">Casals records the stand on it.</p>{/if}
            {:else if action.status === 'APPROVED' && relPayload.not_before}
              <p class="text-primary-900">Scheduled: starts no earlier than {nsToLocal(relPayload.not_before)}.</p>
            {:else if releaseRunning}
              <p class="text-primary-900">{inWindow ? 'In the maintenance window.' : 'Staging: the stand is still serving.'}</p>
            {/if}
            {#if relPayload.maintenance?.message}
              <p class="text-xs text-primary-500">Maintenance page: “{relPayload.maintenance.message}”{#if relPayload.maintenance.duration_seconds} · about {Math.round(relPayload.maintenance.duration_seconds / 60)} min{/if}</p>
            {/if}
          </div>
          {#if releaseRunning && $isAuthenticated && releaseStand}
            <button class="btn-ghost btn-sm text-red-700" type="button" disabled={busy} onclick={abortRelease}>
              {inWindow ? 'Roll back' : 'Cancel release'}
            </button>
          {/if}
        </div>
        <ol class="space-y-0.5 text-xs">
          {#each relSteps as step, i (i)}
            <li class="flex items-center gap-2 {step.window ? 'pl-3 border-l-2 border-amber-300' : 'pl-3.5'}">
              <span class="w-3 text-center {step.state === 'done' ? 'text-emerald-600' : step.state === 'failed' ? 'text-red-600' : step.state === 'current' ? 'text-amber-600' : 'text-primary-300'}">
                {step.state === 'done' ? '✓' : step.state === 'failed' ? '✕' : step.state === 'current' ? '●' : '○'}
              </span>
              <span class={step.state === 'pending' ? 'text-primary-400' : 'text-primary-800'}>{step.label}</span>
              {#if step.role}<span class="font-mono text-primary-400">{step.role}</span>{/if}
              {#if step.cid && step.cid !== step.role}<span class="font-mono text-[10px] text-primary-300 break-all">{step.cid}</span>{/if}
            </li>
          {/each}
        </ol>
        <p class="text-[10px] text-primary-400">Steps on the amber line run while frontends show the maintenance page.</p>
      </section>
    {:else if $isAuthenticated && action.status && !isBatonTerminal(action.status) && action.status !== 'PENDING'}
      <div>
        <button class="btn-primary btn-sm" type="button" disabled={busy} onclick={runPipeline}>
          {busy ? 'Running…' : action.status === 'APPROVED' ? 'Run pipeline' : 'Continue pipeline'}
        </button>
      </div>
    {/if}

    <section class="rounded-lg border border-[var(--color-border-primary)] bg-white divide-y divide-[var(--color-border-primary)]">
      <div class="px-4 py-3 grid gap-3 sm:grid-cols-2">
        <div>
          <p class="text-[10px] font-semibold uppercase tracking-wider text-primary-400">Proposed by</p>
          <p class="font-mono text-xs text-primary-800 break-all mt-1">
            {action.proposed_by || '—'}
            {#if action.proposed_by && you(action.proposed_by)}<span class="text-emerald-700"> you</span>{/if}
            {#if action.proposed_by}<CopyButton text={action.proposed_by} label="proposer principal" />{/if}
          </p>
        </div>
        <div>
          <p class="text-[10px] font-semibold uppercase tracking-wider text-primary-400">Proposed</p>
          <p class="text-sm text-primary-800 mt-1">{formatActionTimestamp(action.proposed_at)}</p>
        </div>
        <div>
          <p class="text-[10px] font-semibold uppercase tracking-wider text-primary-400">Baton</p>
          <p class="font-mono text-xs text-primary-800 break-all mt-1">{canisterId} <CopyButton text={canisterId} label="Baton canister id" /></p>
        </div>
        {#if action.approval_path}
          <div>
            <p class="text-[10px] font-semibold uppercase tracking-wider text-primary-400">Approval path</p>
            <p class="text-sm text-primary-800 mt-1">{action.approval_path}</p>
          </div>
        {/if}
        {#if bakeWindow != null}
          <div>
            <p class="text-[10px] font-semibold uppercase tracking-wider text-primary-400">Bake window</p>
            <p class="text-sm text-primary-800 mt-1">{bakeWindow}s</p>
          </div>
        {/if}
        {#if action.bake_until}
          <div>
            <p class="text-[10px] font-semibold uppercase tracking-wider text-primary-400">Bake until</p>
            <p class="text-sm text-primary-800 mt-1">{formatActionTimestamp(action.bake_until)}</p>
          </div>
        {/if}
      </div>
    </section>

    {#if approvalView}
      <ApprovalViewBlocks view={approvalView} />
    {/if}

    <section class="space-y-2">
      <h2 class="text-xs font-semibold uppercase tracking-wide text-primary-400">Approvals</h2>
      <ul class="rounded-lg border border-[var(--color-border-primary)] bg-white divide-y divide-[var(--color-border-primary)]">
        {#each approvals as signer (signer)}
          <li class="px-4 py-2 flex items-center justify-between gap-3">
            <span class="font-mono text-xs text-primary-800 break-all">
              {signer}
              {#if you(signer)}<span class="text-emerald-700"> you</span>{/if}
            </span>
            <span class="text-xs text-emerald-700 shrink-0">approved</span>
          </li>
        {/each}
        {#if action.status === 'PENDING'}
          {#each waiting as signer (signer)}
            <li class="px-4 py-2 flex items-center justify-between gap-3">
              <span class="font-mono text-xs text-primary-500 break-all">
                {signer}
                {#if you(signer)}<span class="text-emerald-700"> you</span>{/if}
              </span>
              <span class="text-xs text-primary-400 shrink-0">waiting</span>
            </li>
          {/each}
        {/if}
        {#if approvals.length === 0 && action.status !== 'PENDING'}
          <li class="px-4 py-2 text-xs text-primary-400">No approvals recorded.</li>
        {/if}
      </ul>
    </section>

    {#if action.snapshot_refs && Object.keys(action.snapshot_refs).length}
      <section class="space-y-2">
        <h2 class="text-xs font-semibold uppercase tracking-wide text-primary-400">Snapshots</h2>
        <ul class="rounded-lg border border-[var(--color-border-primary)] bg-white divide-y divide-[var(--color-border-primary)]">
          {#each Object.entries(action.snapshot_refs) as [cid, ref] (cid)}
            <li class="px-4 py-2 space-y-1">
              <p class="font-mono text-xs text-primary-800 break-all">{cid}</p>
              <p class="font-mono text-xs text-primary-500 break-all">{ref}</p>
            </li>
          {/each}
        </ul>
      </section>
    {/if}

    {#if logLines.length || busy}
      <BatonPipelineLog
        lines={logLines}
        status={pipelineStatus || action.status}
        busy={busy}
        title="Pipeline log"
        maxHeight="16rem"
      />
    {/if}
  {/if}
</div>

<style>
  .badge {
    display: inline-block;
    padding: 0.125rem 0.5rem;
    border-radius: 9999px;
    font-size: 0.75rem;
    font-weight: 500;
  }
  .badge-neutral {
    background: var(--color-bg-tertiary);
    color: var(--color-text-secondary);
  }
  .badge-ok {
    background: #dcfce7;
    color: #166534;
  }
  .badge-warn {
    background: #fef3c7;
    color: #92400e;
  }
  .badge-err {
    background: #fee2e2;
    color: #991b1b;
  }
</style>
