<script lang="ts">
  import type { RowView } from '$lib/uploadRows';
  import { duration } from '$lib/uploadSteps';
  import { formatBytes } from '$lib/wasmStorePath';
  import StepList from './StepList.svelte';

  let { row }: { row: RowView } = $props();
  let open = $state(false);

  const active = $derived(['sending', 'checking', 'reading', 'pinning'].includes(row.state));
  const icon = $derived(
    row.state === 'done' || row.state === 'skipped'
      ? 'border-emerald-600 bg-emerald-600 text-white'
      : row.state === 'failed'
        ? 'border-red-600 bg-red-600 text-white'
        : active
          ? 'border-blue-600 bg-white'
          : 'border-primary-300 bg-white',
  );
</script>

<li class="border-b border-primary-100 last:border-b-0" data-upload-row={row.key} data-state={row.state}>
  <div class="flex items-start gap-3 px-4 py-3">
    <span class="mt-0.5 flex h-[19px] w-[19px] shrink-0 items-center justify-center rounded-full border text-[11px] font-bold {icon}">
      {#if row.state === 'done' || row.state === 'skipped'}✓{:else if row.state === 'failed'}✕{:else if active}<span class="h-2 w-2 animate-pulse rounded-full bg-blue-600"></span>{/if}
    </span>
    <div class="min-w-0 flex-1">
      <div class="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <span class="font-mono text-sm text-primary-900 break-all">{row.name}</span>
        <span class="badge border border-primary-200 bg-primary-50 text-[10px] uppercase tracking-wide text-primary-600">{row.kind === 'wasm' ? 'WASM' : 'Bundle'}</span>
        <span class="text-xs text-primary-400">{formatBytes(row.size)}</span>
      </div>
      <p class="mt-0.5 break-words text-xs {row.state === 'failed' ? 'text-red-700' : 'text-primary-500'}">{row.line}</p>
      {#if row.progress !== undefined}
        <div class="mt-1.5 h-1.5 w-full overflow-hidden rounded bg-primary-100">
          <div class="h-1.5 bg-blue-600 transition-all" style:width={`${row.progress}%`}></div>
        </div>
      {/if}
      {#if open && row.steps}
        <div class="mt-3 rounded-lg border border-[var(--color-border-primary)] px-4 py-3">
          <StepList rows={row.steps} />
          <p class="mt-2 break-all font-mono text-[11px] text-primary-400">{row.target}</p>
        </div>
      {/if}
    </div>
    <div class="flex shrink-0 items-center gap-2">
      <span class="text-xs tabular-nums text-primary-400">{row.seconds ? duration(row.seconds) : ''}</span>
      {#if row.steps}
        <button type="button" class="btn-ghost btn-sm px-1.5 text-xs" onclick={() => (open = !open)} aria-expanded={open} aria-label="Steps of {row.name}">
          {open ? 'Hide steps' : 'Steps'}
        </button>
      {/if}
    </div>
  </div>
</li>
