<script lang="ts">
  // Pin a WASM the store already holds, by its store key and the sha256 the store computed. Uploading new files is the
  // upload page's (/artifacts/upload/new).
  import { untrack } from 'svelte';
  import { fade, scale } from 'svelte/transition';
  import { canDo } from '$lib/auth';
  import { wasmAuthorize } from '$lib/api';
  import { inferWasmType } from '$lib/canisterTypes';
  import { formatBytes, parseWasmFilename, storeKey, upgradeMemoryKeepForWasm, WASM_NAMESPACE } from '$lib/wasmStorePath';

  interface Props {
    existing: { path: string; sha256: string; size: number };
    ondone?: () => void;
    oncancel?: () => void;
  }

  let { existing, ondone, oncancel }: Props = $props();

  // The parent mounts a fresh modal per open, so the initial file is what seeds the form.
  const initial = untrack(() => existing);
  const parsed = parseWasmFilename(initial.path);

  let family = $state(parsed.family);
  let version = $state(parsed.version);
  let kind = $state<'backend' | 'frontend'>('backend');
  let wasmType = $state(inferWasmType(parsed.family) ?? '');
  /** "" follows the wasm type. "true"/"false" overrides it for this catalog row. */
  let memoryKeep = $state('');
  let error = $state('');
  let busy = $state(false);

  const key = $derived(version ? `${family}@${version}` : family);
  const path = initial.path.startsWith('/') ? initial.path : storeKey(WASM_NAMESPACE, initial.path);
  const mayAuthorize = canDo('wasm.authorize');

  async function authorize() {
    error = '';
    busy = true;
    try {
      await wasmAuthorize({
        key, path, sha256: initial.sha256, kind, type: wasmType,
        memory_keep: memoryKeep === 'true' || (!memoryKeep && upgradeMemoryKeepForWasm({ key, wasm_type: wasmType })) ? 'true' : '',
      });
      ondone?.();
    } catch (e: any) {
      error = e?.message ?? String(e);
    } finally {
      busy = false;
    }
  }
</script>

<div class="fixed inset-0 z-40 flex items-center justify-center" transition:fade={{ duration: 150 }}>
  <button type="button" class="absolute inset-0 bg-primary-900/40 backdrop-blur-sm" aria-label="Close" onclick={() => !busy && oncancel?.()}></button>
  <div class="relative bg-white rounded-xl shadow-xl max-w-lg w-full mx-4 p-6 max-h-[90vh] overflow-y-auto" transition:scale={{ start: 0.95, duration: 200 }}>
    <h3 class="text-lg font-semibold text-primary-900 mb-1">Authorize store file</h3>
    <p class="text-sm text-primary-500 mb-4">Pin a file already in the <span class="font-mono">casals-store</span> store so canisters may run it.</p>

    {#if error}
      <div class="mb-4 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div>
    {/if}

    <div class="space-y-4">
      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="label" for="authorize-family">Family <span class="text-red-500">*</span></label>
          <input id="authorize-family" class="input font-mono" bind:value={family} disabled={busy} placeholder="hello-world-basilisk" />
        </div>
        <div>
          <label class="label" for="authorize-version">Version</label>
          <input id="authorize-version" class="input font-mono" bind:value={version} disabled={busy} placeholder="1.0.0" />
        </div>
      </div>

      <div>
        <label class="label" for="authorize-path">Store path</label>
        <input id="authorize-path" class="input font-mono text-xs" value={path} readonly />
      </div>

      <div class="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800">
        <div class="flex justify-between gap-3"><span>sha256 the store kept</span><span>{formatBytes(initial.size)}</span></div>
        <div class="font-mono break-all mt-0.5">{initial.sha256}</div>
      </div>

      {#if $mayAuthorize === false}
        <div class="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
          Authorizing a store file takes the <span class="font-mono">wasm.authorize</span> permission (or a controller).
        </div>
      {:else}
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="label" for="authorize-kind">Kind</label>
            <select id="authorize-kind" class="input" bind:value={kind} disabled={busy}>
              <option value="backend">Backend</option>
              <option value="frontend">Frontend</option>
            </select>
          </div>
          <div>
            <label class="label" for="authorize-type">WASM type</label>
            <select id="authorize-type" class="input" bind:value={wasmType} disabled={busy}>
              <option value="">(infer from family name)</option>
              <option value="motoko">Motoko</option>
              <option value="rust">Rust</option>
              <option value="basilisk">Basilisk</option>
              <option value="baton">Baton</option>
              <option value="multisig">Multisig</option>
              <option value="assets">Assets (certified)</option>
            </select>
          </div>
        </div>
        <div>
          <label class="label" for="authorize-memory-keep">Wasm heap on upgrade</label>
          <select id="authorize-memory-keep" class="input" bind:value={memoryKeep} disabled={busy}>
            <option value="">Follow the wasm type</option>
            <option value="true">Keep (Motoko enhanced persistence)</option>
            <option value="false">Do not keep (legacy Motoko)</option>
          </select>
          <p class="text-xs text-primary-400 mt-1">
            Current Motoko keeps the heap. Rust, Basilisk, and asset canisters must not. Override only for a Motoko build compiled with <span class="font-mono">--legacy-persistence</span>.
          </p>
        </div>
      {/if}
    </div>

    <div class="flex justify-end gap-2 mt-6">
      <button type="button" class="btn-secondary btn-sm" onclick={() => oncancel?.()} disabled={busy}>Cancel</button>
      {#if $mayAuthorize !== false}
        <button type="button" class="btn-primary btn-sm" onclick={authorize} disabled={busy || !family.trim()}>{busy ? 'Authorizing…' : `Authorize ${key || ''}`}</button>
      {/if}
    </div>
  </div>
</div>
