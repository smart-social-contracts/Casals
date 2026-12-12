<script lang="ts">
  import { fade, scale } from 'svelte/transition';
  import { refOf, type Artifact } from '$lib/artifacts';
  import { formatBytes } from '$lib/wasmStoreClient';

  interface Props {
    artifacts: Artifact[];
    /** Canisters whose bundle or module could not be determined. */
    unplaced?: string[];
    /** Deletes them, reporting each step. Rejects with what went wrong. */
    ondelete: (say: (step: string) => void) => Promise<void>;
    onclose: () => void;
  }

  let { artifacts, unplaced = [], ondelete, onclose }: Props = $props();

  let step = $state('');
  let error = $state('');

  const bytes = $derived(artifacts.reduce((n, a) => n + a.bytes, 0));

  async function confirm() {
    error = '';
    step = 'Checking that nothing uses them…';
    try {
      await ondelete((s) => (step = s));
      onclose();
    } catch (e: any) {
      error = e?.message ?? String(e);
      step = '';
    }
  }

  function close() {
    if (!step) onclose();
  }
</script>

<div class="fixed inset-0 z-40 flex items-center justify-center" transition:fade={{ duration: 150 }}>
  <button type="button" class="absolute inset-0 bg-primary-900/40 backdrop-blur-sm" aria-label="Close" onclick={close}></button>
  <div class="relative bg-white rounded-xl shadow-xl max-w-lg w-full mx-4 p-6" transition:scale={{ start: 0.95, duration: 200 }}>
    <h3 class="text-lg font-semibold text-primary-900 mb-1">
      Delete {artifacts.length === 1 ? 'this artifact' : `${artifacts.length} artifacts`}?
    </h3>
    <p class="text-sm text-primary-500 mb-3">
      Nothing uses {artifacts.length === 1 ? 'it' : 'them'}. This erases {formatBytes(bytes)} from the store for good: to go back to one
      of these versions, you would have to upload it again.
    </p>
    <ul class="max-h-48 overflow-y-auto rounded-lg border border-[var(--color-border-primary)] bg-primary-50 px-3 py-2 font-mono text-xs leading-relaxed text-primary-700">
      {#each artifacts as a (a.id)}<li class="break-all">{refOf(a)}</li>{/each}
    </ul>
    {#if unplaced.length}
      <p class="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
        Casals can't tell what {unplaced.join(', ')} {unplaced.length === 1 ? 'runs or serves' : 'run or serve'}. Check that first.
      </p>
    {/if}
    {#if error}
      <p class="mt-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>
    {/if}
    <div class="flex items-center justify-end gap-3 mt-5">
      {#if step}<span class="mr-auto text-xs text-primary-500" role="status">{step} Keep this page open.</span>{/if}
      <button type="button" class="btn-secondary btn-sm" onclick={close} disabled={!!step}>Cancel</button>
      <button type="button" class="btn-primary btn-sm !bg-none !bg-red-600 hover:!bg-red-700 !border-red-700" onclick={confirm} disabled={!!step}>
        {step ? 'Deleting…' : 'Delete'}
      </button>
    </div>
  </div>
</div>
