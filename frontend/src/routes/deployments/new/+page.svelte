<script lang="ts">
  // The review before a deployment: what runs now, what will run, and what could go wrong. Starting it moves this
  // tab to the deployment's own page.
  import { onDestroy, untrack } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/stores';
  import {
    backendCanisterId, canisterSet, deploymentStart, loadView, orchestraExport, wasmList,
    type CanisterRow, type OrchestraView, type Wasm,
  } from '$lib/api';
  import { isController } from '$lib/auth';
  import { deployRefusal, type RefusalContext } from '$lib/conductorRefusals';
  import { familyOf, versionOptions } from '$lib/createCanisterForm';
  import { changeOf, deploymentPath, versionLabel } from '$lib/deployment';
  import { installArgPayload, sheetInstallArgFor } from '$lib/installArg';
  import { batonConsoleUrl, batonIdInStand } from '$lib/orchestrationNav';
  import { readCallError } from '$lib/callError';
  import { pageTitle } from '$lib/stores/pageTitle';
  import CopyButton from '$lib/components/CopyButton.svelte';

  const canisterName = $derived($page.url.searchParams.get('canister') ?? '');

  let loading = $state(true);
  let loadError = $state('');
  let view = $state.raw<OrchestraView | null>(null);
  let catalog = $state.raw<Wasm[]>([]);
  let sheetArg = $state('');
  /** False for a commander of one stand: the stored init argument is then not shown, which is not the same as empty. */
  let sheetRead = $state(true);

  let key = $state('');
  let reinstall = $state(false);
  let installArg = $state('');
  let confirmName = $state('');
  let starting = $state(false);
  let startError = $state('');

  const stand = $derived(view?.sections.flatMap((s) => s.stands).find((st) => st.canisters.some((c) => c.name === canisterName)));
  const canister = $derived<CanisterRow | undefined>(stand?.canisters.find((c) => c.name === canisterName));
  const batonId = $derived(stand ? batonIdInStand(stand) : '');
  const options = $derived(canister ? versionsFor(canister, catalog) : []);
  const target = $derived(catalog.find((w) => w.key === key));
  const change = $derived(canister && target ? changeOf(canister, target) : null);
  // What the conductor would refuse, in its own words: said here, before Start.
  const refusalCtx = $derived<RefusalContext | null>(view ? {
    isController: $isController === true,
    conductorId: view.orchestra.canister_id || backendCanisterId(),
    storeId: view.orchestra.store_id,
    frontendId: view.orchestra.frontend_id,
    multisigId: view.orchestra.multisig_id,
  } : null);
  const refusedDeploy = $derived(canister && key && refusalCtx ? deployRefusal(key, canister, refusalCtx) : null);
  const ready = $derived(!!target && !starting && !refusedDeploy && (!reinstall || confirmName.trim() === canisterName));

  $effect(() => pageTitle.set(canisterName ? `Deploy ${canisterName}` : 'Deploy'));
  onDestroy(() => pageTitle.set(''));

  $effect(() => {
    const name = canisterName;
    untrack(() => (name ? void load(name) : (loading = false)));
  });

  /** The versions of what it runs; for a canister Casals knows no WASM of, every WASM of its kind, none preselected. */
  function versionsFor(c: CanisterRow, wasms: Wasm[]) {
    const own = versionOptions(familyOf(c.wasm), wasms);
    if (own.length) return own;
    const all = wasms.filter((w) => w.kind === c.kind).map((w) => ({ value: w.key, label: w.key }));
    return [{ value: '', label: 'Choose a WASM…' }, ...all.sort((a, b) => a.label.localeCompare(b.label))];
  }

  async function load(name: string) {
    loading = true;
    loadError = '';
    try {
      const [v, wasms, sheet] = await Promise.all([loadView(), wasmList(), orchestraExport().catch(() => null)]);
      view = v;
      catalog = wasms;
      sheetRead = !!sheet;
      sheetArg = installArg = sheetInstallArgFor(sheet, name);
      const found = v.orchestra.canisters.find((c) => c.name === name);
      const offered = found ? versionsFor(found, wasms) : [];
      const asked = $page.url.searchParams.get('wasm');
      key = offered.find((o) => o.value === asked)?.value ?? offered[0]?.value ?? '';
    } catch (e: any) {
      loadError = e?.message ?? String(e);
    } finally {
      loading = false;
    }
  }

  async function start(event: Event) {
    event.preventDefault();
    if (!ready || !canister) return;
    starting = true;
    startError = '';
    try {
      const arg = reinstall ? installArgPayload(installArg) : undefined;
      if (arg !== undefined && arg !== sheetArg) await canisterSet({ canister: canister.name, install_arg: arg });
      const { id } = await deploymentStart({ canister: canister.name, wasm: key, reinstall });
      await goto(deploymentPath(id), { replaceState: true });
    } catch (e: any) {
      startError = readCallError(e?.message ?? String(e)).reason;
      starting = false;
    }
  }
</script>

<div class="mx-auto max-w-2xl space-y-5">
  <div>
    <a href="/orchestra" class="text-xs text-primary-500 hover:text-primary-800">← Orchestra</a>
    <h1 class="mt-2 text-xl font-semibold text-primary-900">Deploy {canisterName}</h1>
    {#if canister && stand}
      <p class="mt-1 flex flex-wrap items-center gap-x-2 text-sm text-primary-500">
        <span>{stand.name}</span><span class="text-primary-300">·</span>
        <span class="font-mono text-xs">{canister.canister_id}</span>
        <CopyButton text={canister.canister_id} label="canister id" />
      </p>
    {/if}
  </div>

  {#if loading}
    <div class="card space-y-3 p-6"><div class="skeleton h-5 w-1/3"></div><div class="skeleton h-16 w-full"></div></div>
  {:else if loadError}
    <div class="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800" role="alert">{loadError}</div>
  {:else if !canister}
    <div class="card p-6 text-sm text-primary-600">
      {canisterName ? `This orchestra has no canister named “${canisterName}” that you can see.` : 'Choose a canister on the Orchestra page, then click Deploy.'}
    </div>
  {:else if batonId}
    <div class="card space-y-3 p-6 text-sm text-primary-600">
      <p>The stand {stand?.name} is upgraded through its Baton: propose the new version there, and its approvers decide.</p>
      <a class="btn-primary btn-sm" href={batonConsoleUrl(batonId)}>Open the Baton</a>
    </div>
  {:else}
    <form class="space-y-5" onsubmit={start}>
      <section class="card p-5 sm:p-6">
        <h2 class="text-xs font-semibold uppercase tracking-wider text-primary-400">What changes</h2>
        <div class="mt-4 grid items-start gap-4 sm:grid-cols-[1fr_auto_1fr]">
          <div class="min-w-0">
            <div class="label">Runs now</div>
            <div class="flex h-[38px] items-center text-lg font-semibold text-primary-900" data-testid="now">
              {canister.wasm ? versionLabel(canister.wasm) : 'Not recorded'}
            </div>
            {#if canister.wasm_hash}
              <div class="mt-1.5 break-all font-mono text-[11px] leading-snug text-primary-400">{canister.wasm_hash}</div>
            {/if}
          </div>
          <div class="hidden pt-7 text-xl text-primary-300 sm:block" aria-hidden="true">→</div>
          <div class="min-w-0">
            <label class="label" for="version">Will run</label>
            <select id="version" class="input font-semibold" bind:value={key} disabled={starting}>
              {#each options as opt (opt.value)}<option value={opt.value}>{opt.label}</option>{/each}
            </select>
            {#if target}
              <div class="mt-1.5 flex items-start gap-1">
                <span class="break-all font-mono text-[11px] leading-snug text-primary-600" data-testid="target-hash">{target.sha256}</span>
                <CopyButton text={target.sha256} label="hash" />
              </div>
            {/if}
          </div>
        </div>

        {#if refusedDeploy}
          <div class="mt-4 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-sm text-red-800" data-testid="refused">{refusedDeploy}</div>
        {/if}

        {#if change === 'older'}
          <div class="mt-4 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2.5 text-sm text-amber-900" data-testid="notice">
            <strong>This goes back to an older version.</strong> It may not understand data the newer one has saved. To take back a
            recent deployment, use Undo on its page instead: that brings the old data back too.
          </div>
        {:else if change === 'same'}
          <div class="mt-4 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2.5 text-sm text-amber-900" data-testid="notice">
            <strong>It already runs this version.</strong> Deploying it again only restarts the program.
          </div>
        {:else if change === 'same-code'}
          <div class="mt-4 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2.5 text-sm text-amber-900" data-testid="notice">
            <strong>The code is identical.</strong> {versionLabel(canister.wasm)} and {versionLabel(key)} have the same hash, so only
            the name Casals shows will change.
          </div>
        {:else if change === 'same-version'}
          <div class="mt-4 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2.5 text-sm text-amber-900" data-testid="notice">
            <strong>Same version name, different code.</strong> {versionLabel(key)} was uploaded again since this was deployed.
          </div>
        {/if}
      </section>

      <section class="card p-5 sm:p-6 {reinstall ? '!border-red-300' : ''}">
        <label class="flex cursor-pointer items-start gap-2.5">
          <input type="checkbox" class="mt-0.5 h-4 w-4 rounded border-primary-300 accent-red-600" bind:checked={reinstall} disabled={starting} />
          <span>
            <span class="block text-sm font-medium {reinstall ? 'text-red-700' : 'text-primary-800'}">Reinstall: erase all its data and start fresh</span>
            <span class="block text-xs text-primary-500">Leave this off for a normal upgrade, which keeps the data.</span>
          </span>
        </label>
        {#if reinstall}
          <div class="mt-4 space-y-4 border-t border-red-100 pt-4">
            <div>
              <label class="label" for="install-arg">Init argument</label>
              <textarea id="install-arg" class="input font-mono text-xs" rows="3" bind:value={installArg} disabled={starting}></textarea>
              {#if !installArg.trim() && !sheetRead}
                <p class="mt-1.5 text-xs text-primary-500">You can't see the stored argument with your permissions. Leave this empty to use it.</p>
              {:else if !installArg.trim()}
                <p class="mt-1.5 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
                  This is empty. A program that needs a value to start, such as a realm, will refuse to install. For a realm of your
                  own, <button type="button" class="font-mono font-semibold underline" onclick={() => (installArg = '("")')}>("")</button> works.
                </p>
              {/if}
            </div>
            <div>
              <label class="label" for="confirm-name">Type <span class="font-mono">{canister.name}</span> to confirm its data can be erased</label>
              <input id="confirm-name" class="input" autocomplete="off" bind:value={confirmName} disabled={starting} />
            </div>
          </div>
        {/if}
      </section>

      {#if startError}
        <div class="whitespace-pre-wrap break-words rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800" role="alert">
          <strong>Not started.</strong> {startError}
        </div>
      {/if}

      <div class="flex flex-wrap items-center justify-between gap-4">
        <p class="max-w-sm text-xs text-primary-500">
          Casals takes a snapshot first, installs, then checks the code that runs. If the install fails, it puts the old version back.
        </p>
        <button type="submit" class="btn-primary" style={reinstall ? 'background:#dc2626;border-color:#b91c1c' : ''} disabled={!ready}>
          {starting ? 'Starting…' : `${reinstall ? 'Erase and install' : 'Deploy'} ${target ? versionLabel(key) : ''}`}
        </button>
      </div>
    </form>
  {/if}
</div>
