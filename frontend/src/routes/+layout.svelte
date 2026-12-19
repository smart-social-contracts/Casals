<script lang="ts">
  import '../app.css';
  import { onMount } from 'svelte';
  import { fade, fly } from 'svelte/transition';
  import { page } from '$app/stores';
  import { initAuth, login, logout, isAuthenticated, principal, accessDenied, dismissAccessDenied, claimAccessCode } from '$lib/auth';
  import { backendCanisterId, initLocalNetworkHints, orchestraGet } from '$lib/api';
  import { readGate } from '$lib/readGate';
  import { toasts } from '$lib/stores/toast';
  import { pageTitle } from '$lib/stores/pageTitle';
  import Toast from '$lib/components/Toast.svelte';
  import AccessDeniedModal from '$lib/components/AccessDeniedModal.svelte';
  import BuildFooter from '$lib/components/BuildFooter.svelte';
  import { NAV_SECTIONS, navLinkActive, visibleNavSections } from '$lib/governanceUx';
  import { currentUpload } from '$lib/uploadJob.svelte';
  import { duration } from '$lib/uploadSteps';

  let { children } = $props();

  // An upload this tab sends, shown on every page but its own until it ends.
  const upload = $derived(currentUpload());
  const showUpload = $derived(!!upload && upload.phase === 'running' && $page.url.pathname !== `/artifacts/upload/${upload.id}`);

  let sidebarOpen = $state(false);
  let isDesktop = $state(false);
  let orchestraName = $state('');
  let currentPath = $derived($page.url.pathname);
  // Facilities the sidebar depends on: a Platform committee entry only makes
  // sense when a multisig canister exists. Re-checked on every navigation so
  // an `apply` that adds one shows up without a reload.
  let hasMultisig = $state(false);
  let navSections = $derived(visibleNavSections(NAV_SECTIONS, { multisig: hasMultisig }));

  // The conductor answers no anonymous reads.
  const publicRead = false;
  const statusFailed = false;
  let authReady = $state(false);
  let gate = $derived(
    readGate({ publicRead, statusFailed, authReady, authenticated: $isAuthenticated, path: currentPath }),
  );

  async function refreshFacilities() {
    try {
      const o = await orchestraGet();
      hasMultisig = !!o.multisig_id;
      orchestraName = o.name.trim();
    } catch {
      /* keep the last known state */
    }
  }
  let mobileSidebarOpen = $derived(sidebarOpen && !isDesktop);

  function toggleSidebar() {
    sidebarOpen = !sidebarOpen;
  }

  function closeSidebar() {
    sidebarOpen = false;
  }

  async function handleLogin() {
    await login(backendCanisterId());
  }

  async function handleClaimAccessCode(code: string) {
    const claimed = await claimAccessCode(code);
    const where = claimed.map((s) => (s === 'orchestra' ? 'the orchestra' : s.replace(':', ' '))).join(', ');
    toasts.success(where ? `Access granted on ${where}` : 'Access granted');
    return claimed;
  }

  $effect(() => {
    void currentPath;
    void $isAuthenticated;
    void refreshFacilities();
  });

  $effect(() => {
    if (!mobileSidebarOpen) return;
    const onKeydown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') closeSidebar();
    };
    window.addEventListener('keydown', onKeydown);
    return () => window.removeEventListener('keydown', onKeydown);
  });

  onMount(() => {
    void initAuth(backendCanisterId())
      .catch(() => {})
      .finally(() => {
        authReady = true;
      });
    void initLocalNetworkHints();

    const mq = window.matchMedia('(min-width: 1024px)');
    const syncViewport = () => {
      isDesktop = mq.matches;
      if (mq.matches) closeSidebar();
    };
    syncViewport();
    mq.addEventListener('change', syncViewport);
    return () => mq.removeEventListener('change', syncViewport);
  });

</script>

<svelte:head>
  <title>{$pageTitle ? `${$pageTitle} · ` : ''}Casals{orchestraName ? ` · ${orchestraName}` : ''}</title>
</svelte:head>

{#snippet sidebarNav()}
  <nav class="flex-1 overflow-y-auto px-3 py-4 space-y-5">
    {#each navSections as section (section.id)}
      <div>
        <p class="px-3 mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-primary-400">
          {section.title}
        </p>
        <ul class="space-y-1">
          {#each section.links as link (link.href)}
            <li>
              <a
                href={link.href}
                onclick={closeSidebar}
                title={link.description ?? ''}
                class="flex items-center justify-between gap-2 px-3 py-2 rounded-lg text-sm font-medium transition-colors {navLinkActive(currentPath, link.href)
                  ? 'bg-primary-100 text-primary-900'
                  : 'text-primary-500 hover:text-primary-800 hover:bg-primary-50'}"
              >
                <span>{link.label}</span>
              </a>
            </li>
          {/each}
        </ul>
      </div>
    {/each}
  </nav>
{/snippet}

{#snippet sidebarFooter()}
  {#if $isAuthenticated}
    <div class="px-4 py-3 border-t border-[var(--color-border-primary)] shrink-0">
      <p class="text-xs text-primary-400 font-mono truncate" title={$principal}>
        {$principal.slice(0, 5)}…{$principal.slice(-5)}
      </p>
    </div>
  {/if}
{/snippet}

<div class="min-h-screen flex flex-col bg-[var(--color-bg-secondary)]" class:overflow-hidden={mobileSidebarOpen}>
  <!-- Header -->
  <header class="sticky top-0 z-30 bg-white border-b border-[var(--color-border-primary)]" style="box-shadow: var(--shadow-sm);">
    <div class="w-full px-4 sm:px-6 h-14 flex items-center justify-between gap-4">
      <div class="flex items-center gap-3 min-w-0">
        <button
          type="button"
          class="btn-ghost btn-sm p-2 relative lg:hidden"
          onclick={toggleSidebar}
          aria-expanded={sidebarOpen}
          aria-controls="app-sidebar"
          aria-label={sidebarOpen ? 'Close menu' : 'Open menu'}
        >
          {#if sidebarOpen}
            <svg class="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
              <path stroke-linecap="round" stroke-linejoin="round" d="M6 18L18 6M6 6l12 12" />
            </svg>
          {:else}
            <svg class="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
              <path stroke-linecap="round" stroke-linejoin="round" d="M3.75 6.75h16.5M3.75 12h16.5m-16.5 5.25h16.5" />
            </svg>
          {/if}
        </button>

        <a href="/" class="flex items-center gap-2.5 group shrink-0">
          <img
            src="/logo.png"
            alt="Casals"
            class="w-8 h-8 object-contain"
            width="32"
            height="32"
          />
          <span class="text-lg font-semibold text-primary-900 group-hover:text-primary-700 transition-colors truncate">
            Casals{#if orchestraName}<span class="text-primary-500 font-medium"> · {orchestraName}</span>{/if}
          </span>
        </a>
      </div>

      <div class="flex items-center gap-3 shrink-0">
        {#if showUpload && upload}
          {@const left = upload.secondsLeft}
          <a
            href="/artifacts/upload/{upload.id}"
            class="flex items-center gap-2 rounded-full border border-blue-200 bg-blue-50 px-3 py-1 text-xs text-blue-800 hover:bg-blue-100"
            data-testid="upload-badge"
          >
            <span class="h-1.5 w-1.5 animate-pulse rounded-full bg-blue-600"></span>
            Uploading {upload.finishedCount}/{upload.rows.length}{upload.piecesTotal ? ` · ${Math.round((upload.piecesSent / upload.piecesTotal) * 100)}%` : ''}{left ? ` · ${duration(left)} left` : ''}
          </a>
        {/if}
        {#if $isAuthenticated}
          <span
            class="hidden sm:block text-xs text-primary-400 font-mono truncate max-w-[160px]"
            title={$principal}
          >
            {$principal.slice(0, 5)}…{$principal.slice(-5)}
          </span>
          <button class="btn-ghost btn-sm" onclick={() => logout()}>
            <svg class="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
              <path stroke-linecap="round" stroke-linejoin="round" d="M15.75 9V5.25A2.25 2.25 0 0013.5 3h-6a2.25 2.25 0 00-2.25 2.25v13.5A2.25 2.25 0 007.5 21h6a2.25 2.25 0 002.25-2.25V15m3 0l3-3m0 0l-3-3m3 3H9" />
            </svg>
            <span class="hidden sm:inline">Log out</span>
          </button>
        {:else}
          <button class="btn-primary btn-sm" onclick={handleLogin}>
            <svg class="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
              <path stroke-linecap="round" stroke-linejoin="round" d="M15.75 6a3.75 3.75 0 11-7.5 0 3.75 3.75 0 017.5 0zM4.501 20.118a7.5 7.5 0 0114.998 0" />
            </svg>
            <span class="hidden sm:inline">Login with Internet Identity</span>
            <span class="sm:hidden">Login</span>
          </button>
        {/if}
      </div>
    </div>
  </header>

  <div class="flex flex-1 min-w-0">
    <aside
      id="app-sidebar"
      class="app-sidebar-desktop hidden lg:flex w-64 shrink-0 flex-col bg-white border-r border-[var(--color-border-primary)]"
      aria-label="Main navigation"
    >
      {@render sidebarNav()}
      {@render sidebarFooter()}
    </aside>

    {#if mobileSidebarOpen}
      <button
        type="button"
        class="fixed inset-0 z-40 cursor-default lg:hidden"
        style="background: var(--color-bg-overlay);"
        aria-label="Close menu"
        onclick={closeSidebar}
        transition:fade={{ duration: 200 }}
      ></button>

      <aside
        class="fixed top-0 left-0 z-50 h-full w-64 bg-white border-r border-[var(--color-border-primary)] flex flex-col lg:hidden"
        style="box-shadow: var(--shadow-xl);"
        transition:fly={{ x: -256, duration: 200 }}
      >
        <div class="h-14 flex items-center gap-2.5 px-4 border-b border-[var(--color-border-primary)] shrink-0">
          <img src="/logo.png" alt="" class="w-7 h-7 object-contain" width="28" height="28" />
          <span class="text-base font-semibold text-primary-900 truncate">
            Casals{#if orchestraName}<span class="text-primary-500 font-medium"> · {orchestraName}</span>{/if}
          </span>
        </div>

        {@render sidebarNav()}
        {@render sidebarFooter()}
      </aside>
    {/if}

    <div class="flex-1 flex flex-col min-w-0">
      <main class="flex-1 w-full px-4 sm:px-6 py-6 sm:py-8">
        {#if gate === 'open'}
          {@render children?.()}
        {:else if gate === 'sign-in'}
          <div class="card max-w-md mx-auto mt-12 p-8 text-center space-y-4">
            <h1 class="text-lg font-semibold text-primary-900">This orchestra is private</h1>
            <p class="text-sm text-primary-500">
              Its commanders and controllers can see it after signing in with Internet Identity.
            </p>
            <button class="btn-primary" onclick={handleLogin}>Login with Internet Identity</button>
          </div>
        {:else}
          <p class="text-sm text-primary-400 text-center mt-12">Loading…</p>
        {/if}
      </main>

      <BuildFooter />
    </div>
  </div>
</div>

<Toast />

{#if $accessDenied}
  <AccessDeniedModal
    message={$accessDenied.message}
    principal={$accessDenied.principal}
    onclose={dismissAccessDenied}
    onclaim={handleClaimAccessCode}
  />
{/if}
