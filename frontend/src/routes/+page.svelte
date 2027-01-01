<script lang="ts">
  import { onMount } from 'svelte';
  import { formatCycles, formatRelativeTime, monitorHealth } from '$lib/api';
  import { healthHeadline, problemView, type HealthReply, type HealthTone } from '$lib/hostedMonitor';

  const LOGS_DOC = 'https://github.com/smart-social-contracts/Casals/blob/main/docs/OPERATIONS.md#canister-logs';
  const BOX: Record<HealthTone, string> = {
    good: 'border-emerald-200 bg-emerald-50',
    warn: 'border-amber-200 bg-amber-50',
    bad: 'border-red-200 bg-red-50',
    none: 'border-primary-200 bg-primary-50',
  };
  const DOT: Record<HealthTone, string> = { good: 'bg-emerald-500', warn: 'bg-amber-500', bad: 'bg-red-500', none: 'bg-primary-300' };

  let reply = $state<HealthReply | null>(null);
  let loading = $state(false);

  async function load() {
    if (loading) return;
    loading = true;
    reply = await monitorHealth();
    loading = false;
  }

  onMount(() => {
    void load();
    const timer = setInterval(() => document.visibilityState === 'visible' && void load(), 60_000);
    return () => clearInterval(timer);
  });

  const health = $derived(reply?.health ?? null);
  const headline = $derived(reply && healthHeadline(reply));
  const problems = $derived((health?.problems ?? []).map((p) => ({ ...p, view: problemView(p) })));
  const total = (kind: string) => problems.reduce((n, p) => n + (p.kind === kind ? (p.count ?? 1) : 0), 0);
  const tiles = $derived.by(() => {
    if (!health) return [];
    const { canisters, logs, treasury } = health;
    const readOn = logs.read ? `in 24 hours, on the ${logs.read} of ${canisters.total} canisters whose logs are read` : 'no log is read';
    return [
      { title: 'Canisters running', value: `${canisters.running} of ${canisters.total}`, href: '/orchestra',
        note: canisters.stopped_from_casals ? `${canisters.stopped_from_casals} stopped from Casals` : 'answered the last check' },
      { title: 'Crashes', value: logs.read ? String(total('crash')) : '—', href: '/orchestra', note: readOn },
      { title: 'Errors logged', value: logs.read ? String(total('error')) : '—', href: '/orchestra', note: readOn },
      { title: 'Treasury', value: treasury.read_at ? formatCycles(treasury.available) : '—', href: '/cycles', note: 'available for refills' },
    ];
  });
</script>

<svelte:head><title>Casals · Health</title></svelte:head>

<div class="space-y-6 animate-fade-in">
  <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
    <div>
      <h1 class="text-2xl font-bold text-primary-900">Health</h1>
      <p class="text-sm text-primary-500 mt-1">Is everything working, and what needs you</p>
    </div>
    <div class="flex items-center gap-3 self-start">
      {#if health?.checked_at}
        <span class="text-xs text-primary-400 italic">checked {formatRelativeTime(health.checked_at, health.now)}</span>
      {/if}
      <button class="btn-secondary btn-sm" onclick={load} disabled={loading}>{loading ? 'Loading…' : 'Refresh'}</button>
    </div>
  </div>

  {#if !headline}
    <div class="skeleton h-24 rounded-xl" role="status" aria-label="Loading the health report"></div>
  {:else}
    <div class="card flex items-start gap-3 p-5 {BOX[headline.tone]}" role="status" data-testid="health-headline" data-tone={headline.tone}>
      <span class="mt-2 h-3 w-3 shrink-0 rounded-full {DOT[headline.tone]}"></span>
      <div>
        <p class="text-xl font-semibold text-primary-900">{headline.title}</p>
        <p class="mt-1 text-sm text-primary-600">
          {headline.text}
          {#if headline.settings}<a href="/settings" class="underline">Open Settings</a>{/if}
        </p>
      </div>
    </div>
  {/if}

  {#if problems.length}
    <ul class="card divide-y divide-primary-100" data-testid="health-problems">
      {#each problems as p, n (n)}
        <li class="flex items-start gap-3 px-5 py-4">
          <span class="mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full {DOT[p.view.tone]}"></span>
          <div class="min-w-0 flex-1">
            <p class="text-sm font-semibold text-primary-900">{p.view.title}</p>
            {#if p.view.detail}<p class="mt-1 break-words font-mono text-xs text-primary-700">{p.view.detail}</p>{/if}
            <p class="mt-1 text-xs text-primary-400">
              {#if p.stand}{p.section} / {p.stand} · {/if}{p.count ? 'last' : 'since'} {formatRelativeTime(p.since, health?.now)}
            </p>
          </div>
          <a href={p.view.href} class="btn-secondary btn-sm shrink-0">{p.view.page}</a>
        </li>
      {/each}
    </ul>
  {/if}

  {#if health}
    <div class="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {#each tiles as t (t.title)}
        <a href={t.href} class="card p-4 hover:bg-primary-50">
          <p class="text-[11px] font-medium uppercase tracking-wide text-primary-500">{t.title}</p>
          <p class="mt-1 font-mono text-2xl font-semibold text-primary-900">{t.value}</p>
          <p class="mt-1 text-xs text-primary-400">{t.note}</p>
        </a>
      {/each}
    </div>

    <div class="card space-y-2 p-5 text-sm text-primary-600" data-testid="health-coverage">
      <h2 class="text-sm font-semibold text-primary-900">What is watched</h2>
      <p>
        Every {Math.round(health.interval_secs / 60)} minutes the monitor asks each canister whether it answers.
        {#if health.logs.read < health.canisters.total}
          It may read the logs of {health.logs.read} of {health.canisters.total} canisters: a crash or an error on the others is not seen.
          <a href={LOGS_DOC} target="_blank" rel="noopener" class="underline">How to let it read them</a>
        {:else}
          It reads the logs of all of them for crashes and errors.
        {/if}
      </p>
      {#if health.logs.lost.length}
        <p>{health.logs.lost.join(', ')} logged more than a log holds between two checks, so some lines were never read.</p>
      {/if}
      <p>
        {#if health.mailed_to}
          Alarms go to {health.mailed_to} email address{health.mailed_to === 1 ? '' : 'es'}.
        {:else}
          <strong class="text-red-700">Nobody gets the alarm emails.</strong> Add and confirm an address in
          <a href="/settings" class="underline">Settings</a>.
        {/if}
      </p>
    </div>
  {/if}
</div>
