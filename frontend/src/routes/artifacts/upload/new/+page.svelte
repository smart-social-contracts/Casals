<script lang="ts">
  // Pick what to upload and look it over before anything is sent. Sending moves this tab to /artifacts/upload/<id>.
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { orchestraGet, wasmList, type Wasm } from '$lib/api';
  import { canDo } from '$lib/auth';
  import { pageTitle } from '$lib/stores/pageTitle';
  import UploadPicker from '$lib/components/UploadPicker.svelte';
  import { currentUpload, startUpload } from '$lib/uploadJob.svelte';
  import { PROPERTIES_FILE, resolvedHeaderNames } from '$lib/assetProperties';
  import { readFile, readFolder } from '$lib/uploadPick';
  import { catalogKey, compare, othersRefusal, problems, sizeOf, targetOf, type Picked, type PickedWasm } from '$lib/uploadPlan';
  import { listStore } from '$lib/wasmStoreClient';
  import { formatBytes } from '$lib/wasmStorePath';

  const canUpload = canDo('wasm.upload');
  const canAuthorize = canDo('wasm.authorize');

  let picked = $state.raw<Picked[]>([]);
  let reading = $state(0);
  let errors = $state<string[]>([]);
  let store = $state.raw<Record<string, string> | null>(null);
  let catalog = $state.raw<Wasm[]>([]);
  let storeError = $state('');
  let pin = $state(true);
  let sending = $state(false);
  let sendError = $state('');

  const running = $derived(currentUpload()?.phase === 'running' ? currentUpload() : null);
  const plans = $derived(store ? picked.map((p) => compare(p, store!)) : []);
  // A pick is blocked by a missing name, a bad or taken target, or an upload that would remove other bundles' files.
  const blocked = $derived.by(() => {
    const out = problems(picked);
    picked.forEach((p, i) => {
      const refusal = plans[i] ? othersRefusal(plans[i]) : null;
      if (refusal && !out[p.id]) out[p.id] = refusal;
    });
    return out;
  });
  const toSend = $derived(plans.reduce((n, c) => n + c.bytes, 0));
  const mayPin = $derived($canAuthorize !== false);
  const ready = $derived(!!picked.length && !!store && !reading && !Object.keys(blocked).length && !sending && !running);

  $effect(() => pageTitle.set('Upload artifacts'));

  onMount(() => {
    void loadStore();
  });

  async function loadStore() {
    storeError = '';
    try {
      const [o, wasms] = await Promise.all([orchestraGet(), wasmList()]);
      catalog = wasms;
      store = await listStore(o.store_id);
    } catch (e: any) {
      storeError = e?.message ?? String(e);
    }
  }

  async function add(files: File[], folders: { name: string; files: File[] }[]) {
    reading += files.length + folders.length;
    const jobs = [
      ...files.map((f) => () => readFile(f)),
      ...folders.map((d) => () => readFolder(d.name, d.files)),
    ];
    for (const [i, job] of jobs.entries()) {
      const label = i < files.length ? files[i].name : `${folders[i - files.length].name}/`;
      try {
        const p = await job();
        picked = [...picked, p];
      } catch (e: any) {
        errors = [...errors, `${label}: ${e?.message ?? e}`];
      } finally {
        reading -= 1;
      }
    }
  }

  /** What a bundle's properties file gives: how many files, and the headers of index.html. */
  function headersOf(bytes: Uint8Array): { files: number; index: string[] } {
    const byFile = resolvedHeaderNames(new TextDecoder().decode(bytes));
    return { files: Object.keys(byFile).length, index: byFile['/index.html'] ?? [] };
  }

  function edit(id: string, change: Partial<Picked>) {
    picked = picked.map((p) => (p.id === id ? ({ ...p, ...change } as Picked) : p));
  }

  function remove(id: string) {
    picked = picked.filter((p) => p.id !== id);
  }

  /** The catalog's word on a WASM about to be pinned under the same name. */
  function pinned(p: PickedWasm): { text: string; warn: boolean } | null {
    const row = catalog.find((w) => w.key === catalogKey(p));
    if (!row) return null;
    return row.sha256 === p.sha256
      ? { text: `${catalogKey(p)} is already pinned to this file.`, warn: false }
      : { text: `${catalogKey(p)} is pinned to another file (sha256 ${row.sha256.slice(0, 12)}…). Pinning this one replaces it for every later deploy.`, warn: true };
  }

  async function send() {
    sendError = '';
    sending = true;
    try {
      const id = await startUpload(picked, plans, { pin: pin && mayPin });
      await goto(`/artifacts/upload/${id}`, { replaceState: true });
    } catch (e: any) {
      sendError = e?.message ?? String(e);
      sending = false;
    }
  }

  const STATUS = {
    new: { text: 'New', style: 'border-emerald-200 bg-emerald-50 text-emerald-700' },
    same: { text: 'Already in the store', style: 'border-primary-200 bg-primary-50 text-primary-600' },
    changes: { text: 'Replaces what is there', style: 'border-amber-200 bg-amber-50 text-amber-800' },
  };
</script>

<div class="mx-auto max-w-4xl space-y-5">
  <a href="/artifacts" class="text-xs text-primary-500 hover:text-primary-800">← Artifacts</a>

  <header class="!mt-2">
    <h1 class="text-xl font-semibold text-primary-900">Upload artifacts</h1>
    <p class="mt-1 text-sm text-primary-600">
      Each file is checked here first. Your browser then sends them to the <span class="font-mono">casals-store</span> canister, which
      keeps each one only if it received exactly the same bytes. Uploading deploys nothing: a canister runs a new version only when
      someone deploys it.
    </p>
  </header>

  {#if $canUpload === false}
    <div class="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800">Uploading needs the <span class="font-mono">wasm.upload</span> permission.</div>
  {/if}

  {#if running}
    <div class="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-900">
      This tab is still sending upload {running.id}. <a class="underline" href="/artifacts/upload/{running.id}">Follow it</a>; a new one can start when it ends.
    </div>
  {/if}

  <UploadPicker onpick={add} disabled={sending} />

  {#if reading}
    <p class="text-xs text-primary-500">Reading and hashing {reading} file{reading === 1 ? '' : 's'}…</p>
  {/if}
  {#each errors as e, i (i)}
    <div class="flex items-start justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
      <span>{e}</span>
      <button type="button" class="shrink-0 underline" onclick={() => (errors = errors.filter((_, j) => j !== i))}>Dismiss</button>
    </div>
  {/each}
  {#if storeError}
    <div class="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
      Could not read what the store holds: {storeError} <button type="button" class="underline" onclick={loadStore}>Try again</button>
    </div>
  {/if}

  {#if picked.length}
    <section class="card divide-y divide-primary-100 p-0" data-testid="picked">
      {#each picked as p, i (p.id)}
        {@const plan = plans[i]}
        <div class="space-y-2 px-4 py-4" data-picked={p.kind}>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex min-w-0 items-center gap-2">
              <span class="badge border border-primary-200 bg-primary-50 text-[10px] uppercase tracking-wide text-primary-600">{p.kind === 'wasm' ? 'WASM' : 'Bundle'}</span>
              <span class="truncate text-xs text-primary-500" title={p.fileName}>{p.fileName}</span>
            </div>
            <div class="flex items-center gap-2">
              {#if plan}<span class="badge border {STATUS[plan.status].style}">{STATUS[plan.status].text}</span>{:else}<span class="text-xs text-primary-400">Comparing with the store…</span>{/if}
              <button type="button" class="btn-ghost btn-sm px-1.5 text-xs" onclick={() => remove(p.id)} disabled={sending}>Remove</button>
            </div>
          </div>

          {#if p.kind === 'wasm'}
            <div class="grid gap-2 sm:grid-cols-[1fr_10rem]">
              <input class="input font-mono" aria-label="Family" value={p.family} oninput={(e) => edit(p.id, { family: e.currentTarget.value })} disabled={sending} placeholder="family" />
              <input class="input font-mono" aria-label="Version" value={p.version} oninput={(e) => edit(p.id, { version: e.currentTarget.value })} disabled={sending} placeholder="version" />
            </div>
            <p class="text-xs text-primary-500">
              <span class="font-mono">{targetOf(p)}</span> · {formatBytes(p.bytes.length)}{p.packedSize ? ` (unpacked from ${formatBytes(p.packedSize)})` : ''} ·
              sha256 <span class="font-mono">{p.sha256.slice(0, 12)}…</span>
            </p>
            {#if plan?.status === 'changes'}
              <p class="text-xs text-amber-800">The store holds another file at this path. Sending replaces it.</p>
            {/if}
            {#if pin && mayPin}
              {@const note = pinned(p)}
              <div class="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-primary-600">
                <label class="flex items-center gap-1.5"><input type="checkbox" checked={p.pin} onchange={(e) => edit(p.id, { pin: e.currentTarget.checked })} disabled={sending} /> Pin as</label>
                <select class="input !w-auto !py-1 text-xs" aria-label="Kind" value={p.canisterKind} onchange={(e) => edit(p.id, { canisterKind: e.currentTarget.value as 'backend' | 'frontend' })} disabled={sending || !p.pin}>
                  <option value="backend">Backend</option>
                  <option value="frontend">Frontend</option>
                </select>
                <select class="input !w-auto !py-1 text-xs" aria-label="WASM type" value={p.wasmType} onchange={(e) => edit(p.id, { wasmType: e.currentTarget.value })} disabled={sending || !p.pin}>
                  <option value="">Type from the name</option>
                  <option value="motoko">Motoko</option>
                  <option value="rust">Rust</option>
                  <option value="basilisk">Basilisk</option>
                  <option value="baton">Baton</option>
                  <option value="multisig">Multisig</option>
                  <option value="assets">Assets (certified)</option>
                </select>
                <select class="input !w-auto !py-1 text-xs" aria-label="Wasm heap on upgrade" title="Current Motoko keeps the heap. Rust, Basilisk and asset canisters must not." value={p.memoryKeep} onchange={(e) => edit(p.id, { memoryKeep: e.currentTarget.value as '' | 'true' | 'false' })} disabled={sending || !p.pin}>
                  <option value="">Heap: follow the type</option>
                  <option value="true">Heap: keep (Motoko)</option>
                  <option value="false">Heap: do not keep (legacy Motoko)</option>
                </select>
              </div>
              {#if note && p.pin}<p class="text-xs {note.warn ? 'text-amber-800' : 'text-primary-500'}">{note.text}</p>{/if}
            {/if}
          {:else}
            <input class="input font-mono" aria-label="Store namespace" value={p.namespace} oninput={(e) => edit(p.id, { namespace: e.currentTarget.value })} disabled={sending} placeholder="frontend/my-app/1.0.0" />
            <p class="text-xs text-primary-500">
              {p.files.length} files · {formatBytes(sizeOf(p))} · bundle sha256 <span class="font-mono">{p.hash.slice(0, 12)}…</span>
              {#if plan && plan.status !== 'new'} · {plan.write.length} to write ({formatBytes(plan.bytes)}), {plan.unchanged} unchanged, {plan.remove.length} to remove{/if}
            </p>
            {@const headers = p.properties ? headersOf(p.properties.bytes) : null}
            <p class="text-xs text-primary-500" data-testid="asset-headers">
              {#if headers}
                Asset headers ({PROPERTIES_FILE}, from .ic-assets.json5): {headers.files} file{headers.files === 1 ? '' : 's'} with properties{#if headers.index.length}; index.html gets {headers.index.join(', ')}{/if}{plan?.properties === 'same' ? ' · unchanged in the store' : ''}.
              {:else if plan?.properties === 'kept'}
                <span class="text-amber-800">No .ic-assets.json5 in this bundle: the namespace keeps the {PROPERTIES_FILE} of an earlier upload, and its headers.</span>
              {:else}
                No .ic-assets.json5 in this bundle: its files get no asset headers.
              {/if}
            </p>
          {/if}
          {#if blocked[p.id]}<p class="text-xs text-red-700">{blocked[p.id]}</p>{/if}
        </div>
      {/each}
    </section>

    <div class="sticky bottom-0 -mx-1 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--color-border-primary)] bg-white px-4 py-3 shadow-sm">
      <div class="text-sm text-primary-700">
        {picked.length} artifact{picked.length === 1 ? '' : 's'} · {store ? `${formatBytes(toSend)} to send` : 'comparing with the store…'}
        {#if mayPin}
          <label class="ml-3 inline-flex items-center gap-1.5 text-xs text-primary-600">
            <input type="checkbox" bind:checked={pin} disabled={sending} /> Pin each WASM when it is in the store
          </label>
        {/if}
        {#if !mayPin}<p class="text-xs text-primary-500">WASMs stay unpinned: pinning needs <span class="font-mono">wasm.authorize</span>.</p>{/if}
      </div>
      <button type="button" class="btn-primary btn-sm" onclick={send} disabled={!ready || $canUpload === false} data-testid="send">
        {sending ? 'Starting…' : `Upload ${picked.length} artifact${picked.length === 1 ? '' : 's'}`}
      </button>
    </div>
    {#if sendError}<div class="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{sendError}</div>{/if}
  {/if}

  {#if $canAuthorize}
    <p class="text-xs text-primary-500">
      A WASM already in the store? <a class="underline hover:text-primary-800" href="/artifacts?authorize=hash">Pin it by its path and sha256</a>.
    </p>
  {/if}
</div>
