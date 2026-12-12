<script lang="ts">
  // /wasms moved to /artifacts. Old links and bookmarks land here; the static
  // build has no server-side redirects.
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  onMount(() => goto('/artifacts', { replaceState: true }));
</script>

<p class="text-sm text-primary-500">Moved to <a class="underline" href="/artifacts">/artifacts</a>…</p>
