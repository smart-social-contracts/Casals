<script lang="ts">
  /**
   * What a proposal will do, field by field (approvalView.ts): warnings first, then one card per block. Every row is
   * shown whole; a long value scrolls inside its box. A field the page does not know is marked and shown as sent.
   */
  import type { ApprovalView } from '$lib/approvalView';
  import CopyButton from '$lib/components/CopyButton.svelte';

  interface Props {
    view: ApprovalView;
    /** What the reader is about to do: approving on a proposal's page, sending in the form's review. */
    before?: 'approving' | 'sending';
  }

  let { view, before = 'approving' }: Props = $props();
</script>

{#if view.warnings.length}
  <section class="rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 space-y-1.5" aria-label="Look at these before {before}">
    <h2 class="text-xs font-semibold uppercase tracking-wide text-amber-900">Look at these before {before}</h2>
    <ul class="list-disc pl-5 space-y-1 text-sm text-amber-900">
      {#each view.warnings as w, i (i)}
        <li class="break-words">{w}</li>
      {/each}
    </ul>
  </section>
{/if}

<section class="space-y-3" aria-label="What this proposal does">
  <h2 class="text-xs font-semibold uppercase tracking-wide text-primary-400">What this proposal does</h2>
  {#each view.blocks as block, b (b)}
    <div class="rounded-lg border border-[var(--color-border-primary)] bg-white">
      <div class="px-4 py-2 border-b border-[var(--color-border-primary)] flex flex-wrap items-center gap-x-3 gap-y-1">
        <p class="text-sm font-medium text-primary-900">{block.title}</p>
        {#if block.canisterId}
          <p class="font-mono text-xs text-primary-500 break-all">{block.canisterId} <CopyButton text={block.canisterId} label="canister id" /></p>
        {/if}
      </div>
      <dl class="divide-y divide-[var(--color-border-primary)]">
        {#each block.rows as r, i (i)}
          <div class="px-4 py-2.5 grid gap-1 sm:grid-cols-[13rem_1fr] sm:gap-4 {r.tone === 'warn' ? 'bg-amber-50' : r.tone === 'raw' ? 'bg-red-50' : ''}">
            <dt class="text-xs {r.tone === 'raw' ? 'font-mono text-red-800' : r.tone === 'warn' ? 'text-amber-900' : 'text-primary-500'} break-words">
              {r.label}
              {#if r.tone === 'raw'}<span class="block font-sans text-[10px] uppercase tracking-wide text-red-700">not known to this page</span>{/if}
            </dt>
            <dd class="min-w-0 space-y-1">
              {#if r.long}
                <pre class="font-mono text-xs text-primary-800 whitespace-pre-wrap break-all max-h-72 overflow-auto rounded border border-[var(--color-border-primary)] bg-[var(--color-bg-secondary,#f8fafc)] p-2">{r.value}</pre>
              {:else}
                <p class="font-mono text-xs text-primary-800 whitespace-pre-wrap break-all">{r.value}</p>
              {/if}
              {#if r.note}<p class="text-xs {r.tone === 'warn' ? 'text-amber-800' : r.tone === 'raw' ? 'text-red-700' : 'text-primary-500'}">{r.note}</p>{/if}
            </dd>
          </div>
        {/each}
      </dl>
    </div>
  {/each}
</section>
