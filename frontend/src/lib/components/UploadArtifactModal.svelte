<script lang="ts">
  import { fade, scale } from 'svelte/transition';
  import { isTarball } from '$lib/bundle';
  import { isWasmModule, readWasmBytes } from '$lib/wasmStoreClient';
  import UploadBundleModal from './UploadBundleModal.svelte';
  import UploadWasmModal from './UploadWasmModal.svelte';

  interface Props {
    knownNamespaces?: string[];
    ondone?: () => void;
    oncancel?: () => void;
    /** Pin a file that is already in the store. Left out when the caller may not authorize. */
    onbyhash?: () => void;
  }

  let { knownNamespaces = [], ondone, oncancel, onbyhash }: Props = $props();

  let wasm = $state.raw<File | null>(null);
  let bundle = $state.raw<File[]>([]);
  let error = $state('');

  let fileInput = $state<HTMLInputElement>();
  let folderInput = $state<HTMLInputElement>();

  async function pickFile(file?: File) {
    if (!file) return;
    error = '';
    try {
      if (isTarball(file.name)) bundle = [file];
      else if (isWasmModule(await readWasmBytes(file))) wasm = file;
      else error = `${file.name} is neither a WASM (.wasm, .wasm.gz) nor a bundle (.tgz, .tar.gz).`;
    } catch (e: any) {
      error = `${file.name} could not be read: ${e?.message ?? e}`;
    }
  }
</script>

{#if wasm}
  <UploadWasmModal file={wasm} {ondone} {oncancel} />
{:else if bundle.length}
  <UploadBundleModal picked={bundle} {knownNamespaces} {ondone} {oncancel} />
{:else}
  <div class="fixed inset-0 z-40 flex items-center justify-center" transition:fade={{ duration: 150 }}>
    <button type="button" class="absolute inset-0 bg-primary-900/40 backdrop-blur-sm" aria-label="Close" onclick={oncancel}></button>
    <div class="relative bg-white rounded-xl shadow-xl max-w-lg w-full mx-4 p-6" transition:scale={{ start: 0.95, duration: 200 }}>
      <h3 class="text-lg font-semibold text-primary-900 mb-4">Upload an artifact</h3>

      {#if error}
        <div class="mb-4 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div>
      {/if}

      <div class="grid grid-cols-2 gap-3">
        <button type="button" class="rounded-lg border border-[var(--color-border-primary)] p-4 text-left hover:bg-primary-50" onclick={() => fileInput?.click()}>
          <span class="block text-sm font-medium text-primary-900">Choose a file</span>
          <span class="block text-xs text-primary-500 mt-1">A WASM (<span class="font-mono">.wasm</span>, <span class="font-mono">.wasm.gz</span>) or a packed bundle (<span class="font-mono">.tgz</span>)</span>
        </button>
        <button type="button" class="rounded-lg border border-[var(--color-border-primary)] p-4 text-left hover:bg-primary-50" onclick={() => folderInput?.click()}>
          <span class="block text-sm font-medium text-primary-900">Choose a folder</span>
          <span class="block text-xs text-primary-500 mt-1">A frontend's built <span class="font-mono">dist/</span>, as a bundle</span>
        </button>
      </div>
      <input bind:this={fileInput} type="file" class="hidden" data-testid="pick-file" accept=".wasm,.gz,.tgz,.tar" onchange={(e) => pickFile(e.currentTarget.files?.[0])} />
      <input bind:this={folderInput} type="file" class="hidden" data-testid="pick-folder" webkitdirectory multiple onchange={(e) => (bundle = Array.from(e.currentTarget.files ?? []))} />

      <div class="flex items-center justify-between gap-2 mt-6">
        {#if onbyhash}
          <button type="button" class="text-xs text-primary-500 underline hover:text-primary-800" onclick={onbyhash}>Authorize a stored WASM by hash</button>
        {/if}
        <button type="button" class="btn-secondary btn-sm ml-auto" onclick={oncancel}>Cancel</button>
      </div>
    </div>
  </div>
{/if}
