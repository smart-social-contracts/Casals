<script lang="ts">
  import { onMount } from 'svelte';
  import { get } from 'svelte/store';
  import { loadView, wasmAuthorize, wasmList, wasmRevoke, wasmUploadBegin, wasmUploadEnd, type OrchestraView, type Wasm } from '$lib/api';
  import { keysToErase, listArtifacts, matchesQuery, refOf, servedBundles, sortArtifacts, useLabel, type Artifact, type SortKey } from '$lib/artifacts';
  import { canDo, identity, isAuthenticated } from '$lib/auth';
  import { bundleHash } from '$lib/bundle';
  import { inferWasmType, wasmTypeTags } from '$lib/canisterTypes';
  import CopyButton from '$lib/components/CopyButton.svelte';
  import DeleteArtifactsModal from '$lib/components/DeleteArtifactsModal.svelte';
  import FormModal, { type Field } from '$lib/components/FormModal.svelte';
  import UploadArtifactModal from '$lib/components/UploadArtifactModal.svelte';
  import UploadWasmModal from '$lib/components/UploadWasmModal.svelte';
  import { canisterModuleHash } from '$lib/controllerAccess';
  import { toasts } from '$lib/stores/toast';
  import { deleteFromStore, formatBytes, formatUploadTime, listStore, storeFiles, uploadEpochMs, type StoreFile } from '$lib/wasmStoreClient';
  import { pathUnderNamespace } from '$lib/wasmStorePath';

  const canAuthorize = canDo('wasm.authorize');
  const canUpload = canDo('wasm.upload');

  // ── what the store holds ─────────────────────────────────────────────────

  let catalog = $state.raw<Wasm[]>([]);
  let view = $state.raw<OrchestraView | null>(null);
  let files = $state.raw<StoreFile[] | null>(null);
  let hashes = $state.raw<Record<string, string>>({});
  /** What canisters the conductor has no record for really run and serve, by canister name. */
  let live = $state.raw<{ modules: Record<string, string>; served: Record<string, string[]> } | null>(null);
  let loading = $state(true);
  let error = $state('');

  const canisters = $derived((view?.orchestra.canisters ?? []).map((c) => (c.wasm_hash ? c : { ...c, wasm_hash: live?.modules[c.name] ?? '' })));
  const artifacts = $derived(listArtifacts({ catalog, files, canisters, sections: view?.orchestra.sections ?? [], served: live?.served, hashes }));

  /** A caller who sees only some stands cannot tell that an artifact is unused. */
  const usageKnown = $derived(!!view && !!live && !view.orchestra.scoped);
  const usageUnknownWhy = $derived(view?.orchestra.scoped ? 'You see only some of the stands, so another one may use it' : 'Checking what uses it…');
  /** Canisters neither the conductor's record nor the IC could place. */
  const unplaced = $derived(canisters.filter((c) => c.canister_id && c.canister_id !== view?.orchestra.store_id
    && (c.kind === 'frontend' ? !c.content && !live?.served[c.name]?.length : !c.wasm && !c.wasm_hash)).map((c) => c.name));

  async function refresh() {
    loading = true;
    error = '';
    try {
      [catalog, view] = await Promise.all([wasmList(), loadView()]);
      files = await storeFiles(view.orchestra.store_id);
      await readBundles();
    } catch (e: any) {
      error = e?.message ?? String(e);
    } finally {
      loading = false;
    }
  }

  /** Hash every bundle, and ask the IC about the canisters the conductor has no record for (its own, until their first upgrade). */
  async function readBundles() {
    const shaByKey = new Map((files ?? []).map((f) => [f.key, f.sha256]));
    const stored = Object.fromEntries(artifacts.filter((a) => a.type === 'Bundle' && a.keys.length).map((a) => [
      refOf(a),
      Object.fromEntries(a.keys.flatMap((key) => {
        const path = pathUnderNamespace(key, refOf(a));
        return path && !path.startsWith('.casals-') ? [[path, shaByKey.get(key)!] as const] : [];
      })),
    ]));
    const modules: Record<string, string> = {};
    const served: Record<string, string[]> = {};
    const hashed: Record<string, string> = {};
    await Promise.allSettled([
      ...Object.entries(stored).map(async ([ns, shas]) => (hashed[ns] = await bundleHash(shas))),
      ...(view?.orchestra.canisters ?? []).filter((c) => c.canister_id).flatMap((c) => [
        c.wasm_hash ? null : canisterModuleHash(c.canister_id, get(identity)).then((h) => (modules[c.name] = h)),
        c.kind !== 'frontend' || c.content || c.canister_id === view?.orchestra.store_id ? null : listStore(c.canister_id).then((shas) => {
          served[c.name] = servedBundles(Object.fromEntries(Object.entries(shas).map(([key, sha]) => [key.slice(1), sha])), stored);
        }),
      ]),
    ]);
    hashes = hashed;
    live = { modules, served };
  }

  onMount(refresh);

  // ── search, filter, sort ─────────────────────────────────────────────────

  const COLUMNS: { key: SortKey; label: string }[] = [
    { key: 'name', label: 'Name' },
    { key: 'version', label: 'Version' },
    { key: 'type', label: 'Type' },
    { key: 'use', label: 'Used by' },
    { key: 'size', label: 'Size' },
    { key: 'uploaded', label: 'Uploaded' },
  ];

  let query = $state('');
  let type = $state<'' | Artifact['type']>('');
  let use = $state<'' | 'used' | 'unused' | 'unauthorized'>('');
  let sortKey = $state<SortKey>('use');
  let sortAsc = $state(true);

  const visible = $derived(sortArtifacts(artifacts.filter((a) =>
    (!type || a.type === type)
    && (!use || (use === 'unauthorized' ? a.status === 'unauthorized' : (use === 'used') === !!a.uses.length))
    && matchesQuery(a, query, tagsOf(a))), sortKey, sortAsc));
  const unauthorized = $derived(artifacts.filter((a) => a.status === 'unauthorized').length);

  function sortBy(key: SortKey) {
    if (sortKey === key) sortAsc = !sortAsc;
    else {
      sortKey = key;
      sortAsc = !['version', 'size', 'uploaded'].includes(key); // newest and biggest first
    }
  }

  function clearFilters() {
    query = '';
    type = '';
    use = '';
  }

  /** A WASM's kind and language, e.g. `backend`, `Basilisk`. */
  function tagsOf(a: Artifact): string[] {
    return a.wasm ? [a.wasm.kind, ...wasmTypeTags(a.wasm.type || inferWasmType(a.name))].filter(Boolean) : [];
  }

  const bytesOf = (rows: Artifact[]) => rows.reduce((n, a) => n + a.bytes, 0);

  // ── delete ───────────────────────────────────────────────────────────────

  let selected = $state<Record<string, boolean>>({});
  let deleting = $state.raw<Artifact[] | null>(null);

  const deletable = $derived(visible.filter((a) => !keptBecause(a)));
  /** Only rows on screen count, so a filter never hides something about to be deleted. */
  const selection = $derived(deletable.filter((a) => selected[a.id]));

  /** Why it cannot be deleted, or '' when it can. */
  function keptBecause(a: Artifact): string {
    if (!$canUpload) return 'Deleting needs the wasm.upload permission';
    if (a.wasm && !$canAuthorize) return 'Deleting a WASM needs the wasm.authorize permission';
    if (a.uses.length) return `Used by ${a.uses.map(useLabel).join(', ')}`;
    return usageKnown ? '' : usageUnknownWhy;
  }

  function selectAll(on: boolean) {
    for (const a of deletable) selected[a.id] = on;
  }

  async function deleteArtifacts(picked: Artifact[], say: (step: string) => void) {
    const id = get(identity);
    if (!id) throw new Error('Log in first.');
    await refresh(); // something may have started using one since the page loaded
    if (error) throw new Error(`Nothing was deleted. ${error}`);
    const rows = artifacts.filter((a) => picked.some((p) => p.id === a.id));
    const kept = rows.find((a) => keptBecause(a));
    if (kept) throw new Error(`Nothing was deleted. ${refOf(kept)}: ${keptBecause(kept)}.`);

    const keys = keysToErase(rows, catalog);
    const pinned = rows.flatMap((a) => (a.wasm ? [a.wasm.key] : []));
    try {
      // The catalog row goes first: if the rest fails, the file is still listed, as not authorized.
      for (const [i, key] of pinned.entries()) {
        say(`Withdrawing ${key} (${i + 1} of ${pinned.length})…`);
        await wasmRevoke(key);
      }
      if (keys.length) {
        say(`Erasing ${keys.length} file${keys.length === 1 ? '' : 's'}…`);
        const { store_id } = await wasmUploadBegin();
        try {
          await deleteFromStore(id, store_id, keys);
        } finally {
          await wasmUploadEnd();
        }
      }
      selected = {};
      toasts.success(rows.length === 1 ? `${refOf(rows[0])} deleted` : `${rows.length} artifacts deleted`);
    } finally {
      await refresh();
    }
  }

  // ── upload and authorize ─────────────────────────────────────────────────

  let uploading = $state(false);
  let authorizing = $state.raw<Artifact | null>(null);
  let byHash = $state(false);
  let modalBusy = $state(false);

  function closeUpload() {
    uploading = false;
    authorizing = null;
    void refresh();
  }

  const byHashFields: Field[] = [
    { name: 'key', label: 'Name', required: true, placeholder: 'hello-world-basilisk' },
    { name: 'version', label: 'Version', placeholder: '1.0.0' },
    { name: 'path', label: 'Store key', required: true, placeholder: '/wasm/hello-world-basilisk@1.0.0.wasm.gz' },
    { name: 'sha256', label: 'WASM sha256', required: true, placeholder: 'a1b2c3…' },
    {
      name: 'kind',
      label: 'Kind',
      type: 'select',
      value: 'backend',
      options: [
        { value: 'backend', label: 'Backend' },
        { value: 'frontend', label: 'Frontend' },
      ],
    },
    {
      name: 'type',
      label: 'WASM type',
      type: 'select',
      value: '',
      options: [
        { value: '', label: '(infer from the name)' },
        { value: 'motoko', label: 'Motoko' },
        { value: 'rust', label: 'Rust' },
        { value: 'basilisk', label: 'Basilisk' },
        { value: 'baton', label: 'Baton' },
        { value: 'multisig', label: 'Multisig' },
        { value: 'assets', label: 'Assets (certified)' },
      ],
    },
  ];

  async function authorizeByHash(values: Record<string, string | boolean>) {
    modalBusy = true;
    try {
      const { key, version, ...rest } = Object.fromEntries(Object.entries(values).map(([k, v]) => [k, String(v).trim()]).filter(([, v]) => v));
      await wasmAuthorize({ ...rest, key: version ? `${key}@${version}` : key });
      toasts.success('WASM authorized');
      byHash = false;
      await refresh();
    } catch (e: any) {
      toasts.error(e?.message ?? 'Failed to authorize the WASM');
    } finally {
      modalBusy = false;
    }
  }
</script>

<svelte:head><title>Casals · Artifacts</title></svelte:head>

<div class="space-y-5 animate-fade-in">
  <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
    <div>
      <h1 class="text-2xl font-bold text-primary-900">Artifacts</h1>
      <p class="text-sm text-primary-500 mt-1">
        The WASMs canisters run and the bundles frontends serve. Uploading one doesn't ship it: deploy it from
        Orchestra or with <span class="font-mono text-xs">casals upgrade</span>.
      </p>
    </div>
    <div class="flex items-center gap-2 self-start shrink-0">
      {#if $isAuthenticated}
        <button class="btn-primary btn-sm" onclick={() => (uploading = true)}>
          <svg class="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
            <path stroke-linecap="round" stroke-linejoin="round" d="M3 16.5v2.25A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75V16.5m-13.5-9L12 3m0 0l4.5 4.5M12 3v13.5" />
          </svg>
          Upload
        </button>
      {/if}
      <button class="btn-secondary btn-sm" onclick={refresh}>
        <svg class="w-4 h-4 {loading ? 'animate-spin' : ''}" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
          <path stroke-linecap="round" stroke-linejoin="round" d="M16.023 9.348h4.992v-.001M2.985 19.644v-4.992m0 0h4.992m-4.993 0l3.181 3.183a8.25 8.25 0 0013.803-3.7M4.031 9.865a8.25 8.25 0 0113.803-3.7l3.181 3.182" />
        </svg>
        Refresh
      </button>
    </div>
  </div>

  {#if error}
    <div class="card border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700" role="alert">{error}</div>
  {/if}

  <div class="flex flex-wrap items-center gap-2">
    <input type="search" class="input !w-auto flex-1 min-w-64" placeholder="Search name, version, hash, canister…" aria-label="Search artifacts" bind:value={query} />
    <select class="input !w-auto" aria-label="Type" bind:value={type}>
      <option value="">All types</option>
      <option value="WASM">WASMs</option>
      <option value="Bundle">Bundles</option>
    </select>
    <select class="input !w-auto" aria-label="Use" bind:value={use}>
      <option value="">Used and unused</option>
      <option value="used">In use</option>
      <option value="unused">Unused</option>
      <option value="unauthorized">Not authorized</option>
    </select>
  </div>

  {#if !artifacts.length && loading}
    <div class="card p-4 space-y-3">
      {#each [1, 2, 3] as n (n)}<div class="skeleton h-5 w-full"></div>{/each}
    </div>
  {:else if !artifacts.length}
    <div class="card p-8 text-center text-sm text-primary-500">Nothing in the store yet. Upload a WASM or a frontend bundle to start.</div>
  {:else}
    <div class="card overflow-hidden">
      <div class="flex items-center justify-between gap-4 min-h-12 px-4 py-2 border-b border-[var(--color-border-primary)] text-xs text-primary-500">
        <span data-testid="count">
          {visible.length === artifacts.length ? artifacts.length : `${visible.length} of ${artifacts.length}`} artifacts · {formatBytes(bytesOf(visible))}
          {#if unauthorized && use !== 'unauthorized'}
            · <button class="font-medium text-amber-700 underline hover:text-amber-900" onclick={() => { clearFilters(); use = 'unauthorized'; }}>{unauthorized} not authorized</button>
          {/if}
        </span>
        {#if selection.length}
          <button class="btn-danger btn-sm" onclick={() => (deleting = selection)}>Delete {selection.length} · {formatBytes(bytesOf(selection))}</button>
        {/if}
      </div>
      <div class="overflow-x-auto">
        <table class="w-full text-sm" data-testid="artifacts">
          <thead>
            <tr class="text-left text-xs font-semibold text-primary-500 uppercase tracking-wider bg-primary-50/60">
              <th class="pl-4 pr-1 py-3 w-8">
                <input
                  type="checkbox"
                  class="w-4 h-4 align-middle accent-primary-800"
                  aria-label="Select every unused artifact shown"
                  title="Select every unused artifact shown"
                  disabled={!deletable.length}
                  checked={!!selection.length && selection.length === deletable.length}
                  indeterminate={!!selection.length && selection.length < deletable.length}
                  onchange={(e) => selectAll(e.currentTarget.checked)}
                />
              </th>
              {#each COLUMNS as c (c.key)}
                <th class="px-3 py-3" aria-sort={sortKey === c.key ? (sortAsc ? 'ascending' : 'descending') : 'none'}>
                  <button class="uppercase tracking-wider whitespace-nowrap hover:text-primary-900 {sortKey === c.key ? 'text-primary-900' : ''}" onclick={() => sortBy(c.key)}>
                    {c.label}<span class="inline-block w-4 text-center" aria-hidden="true">{sortKey === c.key ? (sortAsc ? '↑' : '↓') : ''}</span>
                  </button>
                </th>
              {/each}
              <th class="pr-4 py-3"><span class="sr-only">Hash and actions</span></th>
            </tr>
          </thead>
          <tbody class="divide-y divide-[var(--color-border-primary)]">
            {#each visible as a (a.id)}
              {@const kept = keptBecause(a)}
              {@const ms = uploadEpochMs({ modified_ns: a.modifiedNs })}
              <tr class="transition-colors {selected[a.id] && !kept ? 'bg-primary-50' : 'hover:bg-primary-50/40'}">
                <td class="pl-4 pr-1 py-2.5" title={kept}>
                  <input
                    type="checkbox"
                    class="w-4 h-4 align-middle accent-primary-800 disabled:opacity-30"
                    aria-label={`Select ${refOf(a)}`}
                    disabled={!!kept}
                    bind:checked={() => !kept && !!selected[a.id], (on) => (selected[a.id] = on)}
                  />
                </td>
                <td class="px-3 py-2.5 font-mono font-medium text-primary-900">{a.name}</td>
                <td class="px-3 py-2.5 whitespace-nowrap"><span class="badge badge-neutral font-mono">{a.version || '—'}</span></td>
                <td class="px-3 py-2.5 text-xs text-primary-600" title={tagsOf(a).join(' · ')}>{a.type}</td>
                <td class="px-3 py-2.5 text-xs text-primary-700">
                  {#if a.status === 'unauthorized'}
                    <span class="badge bg-amber-50 text-amber-800 border border-amber-200" title="In the store, but no canister can be installed with it until it is authorized">not authorized</span>
                  {:else if a.status === 'missing'}
                    <span class="badge bg-amber-50 text-amber-800 border border-amber-200" title="The store holds no file for it">no file</span>
                  {/if}
                  {#if a.uses.length}
                    <span title={a.uses.map(useLabel).join('\n')}>
                      {a.uses.slice(0, 3).map(useLabel).join(', ')}{#if a.uses.length > 3}<span class="text-primary-400"> +{a.uses.length - 3} more</span>{/if}
                    </span>
                  {:else if a.status === 'ok'}
                    <span class="text-primary-400" title={usageKnown ? '' : usageUnknownWhy}>{usageKnown ? '—' : live ? 'unknown' : '…'}</span>
                  {/if}
                </td>
                <td class="px-3 py-2.5 text-xs text-primary-600 whitespace-nowrap" title={a.type === 'Bundle' ? `${a.keys.length} files` : ''}>{a.keys.length ? formatBytes(a.bytes) : '—'}</td>
                <td class="px-3 py-2.5 text-xs text-primary-600 whitespace-nowrap" title={ms ? new Date(ms).toLocaleString(undefined, { dateStyle: 'full', timeStyle: 'medium' }) : ''}>{formatUploadTime(ms) || '—'}</td>
                <td class="pr-4 py-1.5">
                  <div class="flex items-center justify-end gap-2">
                    {#if a.status === 'unauthorized' && $canAuthorize}
                      <button class="btn-primary btn-sm" onclick={() => (authorizing = a)}>Authorize</button>
                    {/if}
                    {#if a.sha256}<CopyButton text={a.sha256} label={`hash of ${refOf(a)}`} reveal />{/if}
                  </div>
                </td>
              </tr>
            {:else}
              <tr>
                <td colspan="8" class="px-4 py-8 text-center text-sm text-primary-500">
                  No artifact matches. <button class="underline hover:text-primary-900" onclick={clearFilters}>Clear the filters</button>
                </td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
    </div>
  {/if}
</div>

{#if uploading}
  <UploadArtifactModal
    knownNamespaces={artifacts.filter((a) => a.type === 'Bundle').map(refOf)}
    ondone={closeUpload}
    oncancel={closeUpload}
    onbyhash={$canAuthorize ? () => { uploading = false; byHash = true; } : undefined}
  />
{/if}

{#if authorizing}
  <UploadWasmModal
    existing={{ path: authorizing.keys[0].replace(/^\/wasm\//, ''), sha256: authorizing.sha256, size: authorizing.bytes }}
    ondone={closeUpload}
    oncancel={() => (authorizing = null)}
  />
{/if}

{#if deleting}
  {@const picked = deleting}
  <DeleteArtifactsModal artifacts={picked} {unplaced} ondelete={(say) => deleteArtifacts(picked, say)} onclose={() => (deleting = null)} />
{/if}

{#if byHash}
  <FormModal
    title="Authorize by hash"
    description="Pin a WASM already in the store by its path and sha256"
    fields={byHashFields}
    submitLabel="Authorize"
    busy={modalBusy}
    onsubmit={authorizeByHash}
    oncancel={() => { if (!modalBusy) byHash = false; }}
  />
{/if}
