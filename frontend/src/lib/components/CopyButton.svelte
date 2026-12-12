<script lang="ts">
  import { onDestroy } from 'svelte';
  import { copyText } from '$lib/clipboard';
  import { toasts } from '$lib/stores/toast';

  interface Props {
    text: string;
    /** What is copied, e.g. "ICP account"; names the button for screen readers. */
    label: string;
    /** Show `text` itself in the tooltip, for a value the page does not print. */
    reveal?: boolean;
  }

  let { text, label, reveal = false }: Props = $props();

  let copied = $state(false);
  let timer: ReturnType<typeof setTimeout> | undefined;

  onDestroy(() => clearTimeout(timer));

  let tip = $state<HTMLElement>();

  /** The tip is a popover, so a scrolling table cannot clip it. */
  function showTip(event: Event) {
    if (!tip) return;
    tip.togglePopover(true);
    const button = (event.currentTarget as HTMLElement).getBoundingClientRect();
    const box = tip.getBoundingClientRect();
    tip.style.left = `${Math.max(8, button.right - box.width)}px`;
    tip.style.top = `${button.top - box.height - 6 < 8 ? button.bottom + 6 : button.top - box.height - 6}px`;
  }
  const hideTip = () => tip?.togglePopover(false);

  async function copy() {
    if (!(await copyText(text))) {
      toasts.error('Copy failed');
      return;
    }
    copied = true;
    // A second click restarts the full 1.5 s instead of cutting it short.
    clearTimeout(timer);
    timer = setTimeout(() => {
      copied = false;
    }, 1500);
  }
</script>

<button
  type="button"
  class="icon-btn shrink-0 {copied ? '!text-emerald-600' : ''} {reveal ? 'after:!hidden' : ''}"
  aria-label={copied ? 'Copied' : `Copy ${label}`}
  onclick={copy}
  onmouseenter={showTip}
  onmouseleave={hideTip}
  onfocus={showTip}
  onblur={hideTip}
>
  {#if copied}
    <svg class="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
      <path stroke-linecap="round" stroke-linejoin="round" d="M4.5 12.75l6 6 9-13.5" />
    </svg>
  {:else}
    <svg class="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
      <path stroke-linecap="round" stroke-linejoin="round" d="M15.75 17.25v3.375c0 .621-.504 1.125-1.125 1.125h-9.75a1.125 1.125 0 01-1.125-1.125V7.875c0-.621.504-1.125 1.125-1.125H6.75a9.06 9.06 0 011.5.124m7.5 10.376h3.375c.621 0 1.125-.504 1.125-1.125V11.25c0-4.46-3.243-8.161-7.5-8.876a9.06 9.06 0 00-1.5-.124H9.375c-.621 0-1.125.504-1.125 1.125v3.5m7.5 10.375H9.375a1.125 1.125 0 01-1.125-1.125v-9.25m11.25 2.625v-3.375a1.125 1.125 0 00-1.125-1.125H15.75m4.5 0H18a1.125 1.125 0 01-1.125-1.125V3" />
    </svg>
  {/if}
</button>
{#if reveal}
  <div bind:this={tip} popover="manual" role="tooltip" class="fixed inset-auto m-0 rounded bg-primary-800 px-2.5 py-1.5 text-xs text-white">
    <span class="font-mono">{text}</span>
    <span class="ml-2 text-primary-300">{copied ? 'Copied' : 'Click to copy'}</span>
  </div>
{/if}
