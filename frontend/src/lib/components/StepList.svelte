<script lang="ts">
  import { duration, type StepRow } from '$lib/uploadSteps';

  // The same timeline as a deployment's page: ✓ done, ✕ failed, a pulsing dot for the step running now.
  let { rows }: { rows: StepRow[] } = $props();
</script>

<ol data-testid="steps">
  {#each rows as row, i (row.id)}
    <li class="relative flex gap-3 pb-3 last:pb-0" data-step={row.id} data-state={row.state}>
      {#if i < rows.length - 1}<span class="absolute left-[9px] top-6 h-[calc(100%-1.5rem)] w-px bg-primary-200" aria-hidden="true"></span>{/if}
      <span
        class="mt-0.5 flex h-[19px] w-[19px] shrink-0 items-center justify-center rounded-full border text-[11px] font-bold
        {row.state === 'done' ? 'border-emerald-600 bg-emerald-600 text-white' : row.state === 'failed' ? 'border-red-600 bg-red-600 text-white' : row.state === 'active' ? 'border-blue-600 bg-white' : 'border-primary-300 bg-white'}"
      >
        {#if row.state === 'done'}✓{:else if row.state === 'failed'}✕{:else if row.state === 'active'}<span class="h-2 w-2 animate-pulse rounded-full bg-blue-600"></span>{/if}
      </span>
      <div class="min-w-0 flex-1">
        <div class="flex items-baseline justify-between gap-3">
          <span class="text-sm {row.state === 'todo' ? 'text-primary-400' : row.state === 'failed' ? 'font-medium text-red-700' : row.state === 'active' ? 'font-medium text-primary-900' : 'text-primary-700'}">{row.label}</span>
          <span class="shrink-0 text-xs tabular-nums text-primary-400">{row.seconds === null || (row.seconds === 0 && row.state !== 'active') ? '' : duration(row.seconds)}</span>
        </div>
        {#if row.detail}
          <p class="mt-0.5 break-words text-xs {row.state === 'failed' ? 'text-red-700' : 'text-primary-500'}">{row.detail}</p>
        {/if}
        {#if row.state === 'active' && row.progress !== undefined}
          <div class="mt-1.5 h-1.5 w-full overflow-hidden rounded bg-primary-100">
            <div class="h-1.5 bg-blue-600 transition-all" style:width={`${row.progress}%`}></div>
          </div>
        {/if}
      </div>
    </li>
  {/each}
</ol>
