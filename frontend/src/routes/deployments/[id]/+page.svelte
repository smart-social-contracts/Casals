<script lang="ts">
  // One deployment, by the id in the address: live while the conductor works on it, its outcome afterwards. Anyone who
  // can read the canister can open the link; nothing here has to stay open for the work to go on.
  import { onDestroy, untrack } from 'svelte';
  import { page } from '$app/stores';
  import { deploymentGet, deploymentUndo, loadView, type Deployment, type DeploymentStep, type OrchestraView } from '$lib/api';
  import { isController, principal } from '$lib/auth';
  import { readCallError } from '$lib/callError';
  import { canActOnCanister } from '$lib/commanderPermissions';
  import { buildPrincipalLabels, controllerLabel } from '$lib/controllerLabels';
  import { copyText } from '$lib/clipboard';
  import { isFinished, newDeploymentPath, timeline, triedInstall, versionLabel } from '$lib/deployment';
  import { announceDeployment } from '$lib/deploymentNews';
  import { pageTitle } from '$lib/stores/pageTitle';
  import CopyButton from '$lib/components/CopyButton.svelte';

  const POLL_MS = 1500;
  const id = $derived(Number($page.params.id));

  let d = $state.raw<Deployment | null>(null);
  let view = $state.raw<OrchestraView | null>(null);
  let error = $state('');
  let offline = $state(false);
  let linkCopied = $state(false);
  let undoOpen = $state(false);
  let undoBusy = $state(false);
  let undoError = $state('');
  let timer: ReturnType<typeof setTimeout> | undefined;
  let gone = false;

  const from = $derived(d?.previous ? versionLabel(d.previous) : 'the previous version');
  const to = $derived(d ? versionLabel(d.wasm) : '');
  const rows = $derived(d ? timeline(d) : []);
  const finished = $derived(!!d && isFinished(d));
  const undoing = $derived(d?.step === 'undo');
  const failure = $derived(d?.step === 'failed' ? readCallError(d.error) : null);
  const took = $derived(d ? d.log[d.log.length - 1][1] - d.log[0][1] : 0);
  const who = (p: string) => controllerLabel(p, buildPrincipalLabels(view)).display;
  const mayDeploy = $derived(!!d && ($isController === true || canActOnCanister(view, $principal, { name: d.canister }, 'canister.deploy')));

  const STATUS: Record<string, { text: string; style: string }> = {
    done: { text: 'Deployed', style: 'bg-emerald-50 text-emerald-700 border-emerald-200' },
    failed: { text: 'Failed', style: 'bg-red-50 text-red-700 border-red-200' },
    undone: { text: 'Undone', style: 'bg-primary-100 text-primary-700 border-primary-200' },
    undo: { text: 'Undoing', style: 'bg-blue-50 text-blue-700 border-blue-200' },
    queued: { text: 'Waiting', style: 'bg-blue-50 text-blue-700 border-blue-200' },
    running: { text: 'Deploying', style: 'bg-blue-50 text-blue-700 border-blue-200' },
  };
  const status = $derived(d ? (STATUS[d.step] ?? STATUS.running) : null);

  const LABELS = $derived<Partial<Record<DeploymentStep, string>>>({
    queued: 'Wait for the conductor',
    snapshot: 'Take a snapshot of the canister',
    install: d?.mode === 'reinstall' ? `Erase the data and install ${to}` : `Install ${to}`,
    check: 'Check the code that runs',
    restore: d?.untouched ? `Check that ${from} still runs` : `Put ${from} back`,
    undo: `Go back to ${from}`,
  });

  $effect(() => pageTitle.set(d && status ? `${status.text}: ${d.canister} ${to}` : 'Deployment'));
  onDestroy(() => {
    gone = true;
    clearTimeout(timer);
    pageTitle.set('');
  });

  $effect(() => {
    const opened = id;
    untrack(() => {
      clearTimeout(timer);
      d = null;
      error = Number.isInteger(opened) && opened > 0 ? '' : 'This is not a deployment link.';
      if (!error) void poll(opened);
    });
  });
  void loadView().then((v) => (view = v)).catch(() => {});

  async function poll(of: number) {
    const was = d;
    try {
      const got = await deploymentGet(of);
      if (gone || of !== id) return;
      d = got;
      error = '';
      offline = false;
      if (was && was.step !== got.step && isFinished(got)) announceDeployment(got.canister_id);
    } catch (e: any) {
      if (gone || of !== id) return;
      if (!d) error = e?.message ?? String(e);
      else offline = true;
    }
    if (d && (!isFinished(d) || offline)) timer = setTimeout(() => void poll(of), POLL_MS);
  }

  async function undo() {
    if (!d) return;
    undoBusy = true;
    undoError = '';
    try {
      await deploymentUndo(d.canister, d.id);
      undoOpen = false;
      await poll(d.id);
    } catch (e: any) {
      undoError = e?.message ?? String(e);
    } finally {
      undoBusy = false;
    }
  }

  async function copyLink() {
    linkCopied = await copyText(window.location.href);
    setTimeout(() => (linkCopied = false), 1500);
  }

  const time = (secs: number) => new Date(secs * 1000).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  const span = (secs: number) => (secs < 60 ? `${secs} s` : `${Math.floor(secs / 60)} min ${secs % 60} s`);
</script>

<div class="mx-auto max-w-2xl space-y-5">
  <a href="/orchestra" class="text-xs text-primary-500 hover:text-primary-800">← Orchestra</a>

  {#if error}
    <div class="card space-y-2 p-6 text-sm text-primary-600" role="alert">
      <p class="font-semibold text-primary-900">This deployment can't be shown</p>
      <p>{error}</p>
    </div>
  {:else if !d || !status}
    <div class="card space-y-3 p-6"><div class="skeleton h-6 w-1/2"></div><div class="skeleton h-24 w-full"></div></div>
  {:else}
    <header class="!mt-2 flex flex-wrap items-start justify-between gap-3">
      <div class="min-w-0">
        <div class="flex flex-wrap items-center gap-2.5">
          <h1 class="break-words text-xl font-semibold text-primary-900">{d.canister}</h1>
          <span class="badge border {status.style}" data-testid="status">
            {#if !finished}<span class="h-1.5 w-1.5 animate-pulse rounded-full bg-current"></span>{/if}{status.text}
          </span>
        </div>
        <p class="mt-1 text-base text-primary-700">
          {d.previous ? versionLabel(d.previous) : 'Unrecorded version'} <span class="text-primary-300">→</span> <strong>{to}</strong>
          {#if d.mode === 'reinstall'}<span class="badge ml-1 border border-red-200 bg-red-50 text-red-700">Reinstall</span>{/if}
        </p>
        <p class="mt-1 text-xs text-primary-500" title={d.caller}>
          Deployment {d.id}{d.stand ? ` · ${d.stand}` : ''} · started by {who(d.caller)}, {time(d.log[0][1])}
        </p>
      </div>
      <button type="button" class="btn-secondary btn-sm" onclick={copyLink}>{linkCopied ? 'Link copied' : 'Copy link'}</button>
    </header>

    {#if d.step === 'done'}
      <div class="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900" role="status" data-testid="result">
        <p class="font-semibold">{d.canister} now runs {to}</p>
        <p class="mt-0.5 text-xs">{d.error ? 'The undo did not work, so it still does.' : `Checked on the canister after the install. It took ${span(took)}.`}</p>
      </div>
      {#if d.error}
        <div class="whitespace-pre-wrap break-words rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800" role="alert">{readCallError(d.error).reason}</div>
      {/if}
    {:else if d.step === 'undone'}
      <div class="rounded-lg border border-primary-200 bg-white px-4 py-3 text-sm text-primary-800" role="status" data-testid="result">
        <p class="font-semibold">{d.canister} is back on {from}</p>
        <p class="mt-0.5 text-xs text-primary-500">Undone by {who(d.undone_by)}, {time(d.log[d.log.length - 1][1])}. Its data is as it was before this deployment.</p>
      </div>
    {:else if failure}
      <div class="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-900" role="alert" data-testid="result">
        {#if d.restored}
          <p class="font-semibold">{to} could not be installed. {from} is running again.</p>
          <p class="mt-1">It is as it was when this deployment took its snapshot, at {time(d.log.find(([s]) => s === 'snapshot')?.[1] ?? d.log[0][1])}. Anything it saved after that is gone.</p>
        {:else if d.untouched && triedInstall(d)}
          <p class="font-semibold">{to} was refused. {from} kept running, and no data was lost.</p>
        {:else if triedInstall(d)}
          <p class="font-semibold">{to} could not be installed, and {from} could not be put back. This canister needs attention now.</p>
          <p class="mt-1">Its snapshot is still listed under Snapshots in the canister's details on the Orchestra page.</p>
        {:else}
          <p class="font-semibold">The deployment stopped before anything changed. {from} keeps running.</p>
        {/if}
        <p class="mt-2 whitespace-pre-wrap break-words">{failure.reason}</p>
        {#if failure.reason !== failure.detail}
          <details class="mt-2 text-xs">
            <summary class="cursor-pointer text-red-700">Technical details</summary>
            <pre class="mt-1 max-h-60 overflow-y-auto whitespace-pre-wrap break-words font-mono text-[11px]">{failure.detail}</pre>
          </details>
        {/if}
      </div>
    {/if}

    <section class="card p-5 sm:p-6">
      <ol data-testid="timeline">
        {#each rows as row, i (i)}
          <li class="relative flex gap-3 pb-5 last:pb-0">
            {#if i < rows.length - 1}<span class="absolute left-[9px] top-6 h-[calc(100%-1.5rem)] w-px bg-primary-200" aria-hidden="true"></span>{/if}
            <span class="mt-0.5 flex h-[19px] w-[19px] shrink-0 items-center justify-center rounded-full border text-[11px] font-bold
              {row.state === 'done' ? 'border-emerald-600 bg-emerald-600 text-white' : row.state === 'failed' ? 'border-red-600 bg-red-600 text-white' : row.state === 'active' ? 'border-blue-600 bg-white' : 'border-primary-300 bg-white'}">
              {#if row.state === 'done'}✓{:else if row.state === 'failed'}✕{:else if row.state === 'active'}<span class="h-2 w-2 animate-pulse rounded-full bg-blue-600"></span>{/if}
            </span>
            <span class="flex-1 text-sm {row.state === 'todo' ? 'text-primary-400' : row.state === 'failed' ? 'font-medium text-red-700' : row.state === 'active' ? 'font-medium text-primary-900' : 'text-primary-700'}">{LABELS[row.step]}</span>
            <span class="text-xs tabular-nums text-primary-400">{row.seconds === null ? '' : span(row.seconds)}</span>
          </li>
        {/each}
      </ol>
      {#if !finished}
        <p class="mt-4 border-t border-primary-100 pt-3 text-xs text-primary-500">
          {offline ? 'No answer from Casals right now; trying again. The work goes on without this page.' : `${undoing ? 'This' : 'An upgrade'} usually takes about a minute. You can close this tab: the work goes on, and this link shows how it ended.`}
        </p>
      {/if}
    </section>

    <section class="card p-5 text-xs sm:p-6">
      <dl class="grid items-center gap-x-4 gap-y-1.5 sm:grid-cols-[7rem_1fr]">
        <dt class="font-semibold text-primary-500">Canister</dt>
        <dd class="flex items-center gap-1 break-all font-mono text-primary-700">{d.canister_id}<CopyButton text={d.canister_id} label="canister id" /></dd>
        <dt class="font-semibold text-primary-500">{to} hash</dt>
        <dd class="flex items-center gap-1 break-all font-mono text-primary-700">{d.wasm_hash}<CopyButton text={d.wasm_hash} label="hash" /></dd>
        {#if d.previous_hash}
          <dt class="font-semibold text-primary-500">{from} hash</dt>
          <dd class="flex items-center gap-1 break-all font-mono text-primary-700">{d.previous_hash}<CopyButton text={d.previous_hash} label="previous hash" /></dd>
        {/if}
      </dl>
    </section>

    {#if undoOpen}
      <section class="rounded-lg border border-red-300 bg-white p-5 text-sm text-primary-800" data-testid="undo-panel">
        <p class="font-semibold">Go back to {from}?</p>
        <p class="mt-1">This loads the snapshot taken before this deployment. <strong>Everything {d.canister} saved since {time(d.log[1]?.[1] ?? d.log[0][1])} is lost.</strong></p>
        {#if undoError}<p class="mt-2 text-red-700" role="alert">{undoError}</p>{/if}
        <div class="mt-4 flex justify-end gap-3">
          <button type="button" class="btn-secondary btn-sm" onclick={() => (undoOpen = false)} disabled={undoBusy}>Keep {to}</button>
          <button type="button" class="btn-danger btn-sm" onclick={undo} disabled={undoBusy}>{undoBusy ? 'Starting…' : `Go back to ${from}`}</button>
        </div>
      </section>
    {:else if finished && mayDeploy}
      <div class="flex flex-wrap justify-end gap-3">
        {#if d.undoable}<button type="button" class="btn-secondary btn-sm" onclick={() => { undoError = ''; undoOpen = true; }}>Undo…</button>{/if}
        {#if d.step === 'failed'}<a class="btn-secondary btn-sm" href={newDeploymentPath(d.canister, d.wasm)}>Try again…</a>{/if}
      </div>
    {/if}
  {/if}
</div>
