<script lang="ts">
  import { get } from 'svelte/store';
  import {
    backendCanisterId,
    contactRemove,
    loadView,
    meSet,
    monitorKeyGet,
    monitorKeyRotate,
    orchestraSet,
    type OrchestraView,
  } from '$lib/api';
  import {
    describeMonitorState,
    fetchMonitorInstanceStatus,
    fetchMonitorService,
    HOSTED_MONITOR_BASE,
    instanceUrlFor,
    monitorBaseFromInstanceUrl,
    notificationEmailConfirmed,
    registerWithMonitor,
    requestNotificationConfirmation,
    type MonitorInstanceStatus,
  } from '$lib/hostedMonitor';
  import { isAuthenticated, isController, principal } from '$lib/auth';
  import { buildPrincipalLabels, controllerLabel } from '$lib/controllerLabels';
  import { cyclesFromTc, tcText } from '$lib/cyclesField';
  import { ensureFx } from '$lib/fx.svelte';
  import { grantAllows } from '$lib/governanceUx';
  import { claimedGrants } from '$lib/commanderAccess';
  import { canManageSubnetWhitelist } from '$lib/subnetAccess';
  import SubnetWhitelistPanel from '$lib/components/SubnetWhitelistPanel.svelte';
  import { toasts } from '$lib/stores/toast';
  import { copyText } from '$lib/clipboard';
  import { formatCommitDatetime, shortSha } from '$lib/buildIdentity';

  const CURRENCIES = ['USD', 'EUR', 'GBP', 'CHF', 'JPY', 'CNY', 'CAD', 'AUD'];
  const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

  let view = $state<OrchestraView | null>(null);
  let loading = $state(true);
  let error = $state('');
  let saving = $state(false);
  let copied = $state(false);

  let name = $state('');
  let description = $state('');
  let currency = $state('USD');
  let minTc = $state('');
  let topupTc = $state('');
  let reserveTc = $state('');
  let snapshotsKeep = $state(2);
  let standCanisters = $state(0);
  let standCreations = $state(0);
  let canisterTopups = $state(0);
  let addressesKept = $state(0);
  let removing = $state('');
  let savingLimits = $state(false);
  let hostedBase = $state('');
  let monitorUrl = $state('');
  let monitorPrincipal = $state('');
  let monitorStatus = $state<MonitorInstanceStatus | null>(null);
  let monitorNote = $state('');
  let readKey = $state('');
  let rotating = $state(false);

  let email = $state('');
  let emailConfirmed = $state<boolean | null>(null);
  let emailNote = $state('');
  let savingEmail = $state(false);

  const o = $derived(view?.orchestra ?? null);
  const canEdit = $derived(
    $isController === true ||
      claimedGrants(view?.grants ?? []).some((g) => g.principal === $principal && grantAllows(g, 'orchestra.settings')),
  );
  const canEditSubnets = $derived($isController === true || (!!view && canManageSubnetWhitelist(view, $principal)));
  const labels = $derived(view ? buildPrincipalLabels(view) : new Map<string, string>());

  // Cycles in TC, written and read with a dot whatever the browser's language: the same whole number comes back.
  const tc = (cycles: number | undefined) => (cycles ? tcText(cycles) : '');
  function cyclesOf(s: string, what: string): number {
    const cycles = cyclesFromTc(s);
    if (cycles === null) throw new Error(`${what}: write it in TC as digits with a dot, like 1.5 (not "${s.trim()}")`);
    return cycles;
  }

  async function load() {
    loading = true;
    error = '';
    try {
      view = await loadView();
      const x = view.orchestra;
      [name, description, currency] = [x.name, x.description, x.currency || 'USD'];
      [minTc, topupTc, reserveTc] = [tc(x.policy.min), tc(x.policy.topup), tc(x.reserve)];
      snapshotsKeep = x.snapshots_keep ?? 2;
      [standCanisters, standCreations, canisterTopups] = [x.limits.stand_canisters, x.limits.stand_creations_per_day, x.limits.canister_topups_per_day];
      addressesKept = x.limits.notification_addresses ?? 0;
      [monitorUrl, monitorPrincipal] = [x.monitor.url ?? '', x.monitor.principal ?? ''];
      hostedBase = monitorBaseFromInstanceUrl(monitorUrl) || HOSTED_MONITOR_BASE;
      email = x.email;
      readKey = await monitorKeyGet();
      if (monitorUrl) monitorStatus = await fetchMonitorInstanceStatus(monitorUrl, fetch, readKey).catch(() => null);
      await checkEmail();
    } catch (e: any) {
      error = e?.message ?? String(e);
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    if ($isAuthenticated) void load();
  });

  async function checkEmail() {
    const base = monitorBaseFromInstanceUrl(monitorUrl);
    emailConfirmed = email && base ? await notificationEmailConfirmed(base, backendCanisterId(), email, get(principal), fetch, readKey) : null;
  }

  async function lookUpService() {
    try {
      const info = await fetchMonitorService(hostedBase);
      monitorPrincipal = info.principal;
      monitorUrl = instanceUrlFor(hostedBase, backendCanisterId());
      monitorNote = info.registration_enabled === false ? 'This service is not accepting registrations right now.' : '';
    } catch (e: any) {
      monitorNote = e?.message ?? 'Could not reach the monitor service';
    }
  }

  async function save(event: Event) {
    event.preventDefault();
    if (!o) return;
    saving = true;
    try {
      const policy = { min: cyclesOf(minTc, 'Top up below'), topup: cyclesOf(topupTc, 'Top-up amount') };
      const reserve = cyclesOf(reserveTc, 'Reserve');
      await orchestraSet({
        name: name.trim(), description: description.trim(), currency, policy, reserve,
        snapshots_keep: Number(snapshotsKeep),
      });
      const monitorChanged = monitorUrl !== (o.monitor.url ?? '') || monitorPrincipal !== (o.monitor.principal ?? '');
      if (monitorChanged) {
        await orchestraSet({ monitor: monitorUrl ? { principal: monitorPrincipal.trim(), url: monitorUrl.trim() } : {} });
        const base = monitorBaseFromInstanceUrl(monitorUrl);
        if (base) {
          const res = await registerWithMonitor(base, backendCanisterId());
          monitorNote = res.ok ? 'Registered with the monitor.' : `Monitor answered ${res.status}: ${res.detail ?? ''}`;
        }
      }
      toasts.success('Settings saved');
      if (currency !== o.currency) await ensureFx();
      await load();
    } catch (e: any) {
      toasts.error(e?.message ?? 'Failed to save settings');
    } finally {
      saving = false;
    }
  }

  async function saveLimits(event: Event) {
    event.preventDefault();
    savingLimits = true;
    try {
      await orchestraSet({ limits: {
        stand_canisters: Number(standCanisters), stand_creations_per_day: Number(standCreations),
        canister_topups_per_day: Number(canisterTopups), notification_addresses: Number(addressesKept),
      } });
      toasts.success('Limits saved');
      await load();
    } catch (e: any) {
      toasts.error(e?.message ?? 'Failed to save the limits');
    } finally {
      savingLimits = false;
    }
  }

  async function removeContact(who: string) {
    removing = who;
    try {
      await contactRemove(who);
      toasts.success('Address removed');
      await load();
    } catch (e: any) {
      toasts.error(e?.message ?? 'Could not remove the address');
    } finally {
      removing = '';
    }
  }

  async function rotateReadKey() {
    rotating = true;
    try {
      await monitorKeyRotate();
      monitorNote = 'New read key made. The monitor takes it on its next poll; until then its reports may be refused.';
      toasts.success('Read key rotated');
      await load();
    } catch (e: any) {
      toasts.error(e?.message ?? 'Could not rotate the read key');
    } finally {
      rotating = false;
    }
  }

  async function saveEmail(event: Event) {
    event.preventDefault();
    const value = email.trim();
    if (value && !EMAIL_RE.test(value)) return toasts.error('That does not look like an email address');
    savingEmail = true;
    try {
      await meSet(value);
      emailNote = '';
      const base = monitorBaseFromInstanceUrl(monitorUrl);
      if (value && base) {
        const res = await requestNotificationConfirmation(base, backendCanisterId(), value, get(principal), fetch, readKey);
        emailNote = res.ok ? `Confirmation sent to ${value}. Open the link in that message.` : res.detail || 'Could not send the confirmation email';
      }
      toasts.success(value ? 'Email saved' : 'Email removed');
      await checkEmail();
    } catch (e: any) {
      toasts.error(e?.message ?? 'Could not save your email');
    } finally {
      savingEmail = false;
    }
  }

  async function copyPrincipal() {
    if ($principal && (await copyText($principal))) {
      copied = true;
      setTimeout(() => (copied = false), 1500);
    }
  }
</script>

<svelte:head><title>Casals · Settings</title></svelte:head>

<div class="space-y-6 animate-fade-in">
  <div>
    <h1 class="text-2xl font-bold text-primary-900">Settings</h1>
    <p class="text-sm text-primary-500 mt-1">The orchestra's settings, your notification email, and where canisters may be created.</p>
  </div>

  {#if error}
    <div class="card border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>
  {/if}

  {#if loading && !o}
    <div class="card p-6 space-y-4">
      {#each [1, 2, 3, 4] as n (n)}<div class="skeleton h-5 w-full"></div>{/each}
    </div>
  {:else if o}
    <div class="card p-5">
      <h2 class="text-sm font-semibold text-primary-800 mb-3">Platform</h2>
      <dl class="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-3 text-sm">
        <div class="flex justify-between gap-3">
          <dt class="text-primary-500">Conductor</dt>
          <dd class="font-mono text-primary-900 truncate">{o.canister_id}</dd>
        </div>
        <div class="flex justify-between gap-3">
          <dt class="text-primary-500">WASM store</dt>
          <dd class="font-mono text-primary-900 truncate">
            {#if o.store_id}<a href="/artifacts" class="hover:underline">{o.store_id}</a>{:else}—{/if}
          </dd>
        </div>
        <div class="flex justify-between gap-3 sm:col-span-2">
          <dt class="text-primary-500 shrink-0">Monitor</dt>
          <dd class="font-mono text-primary-900 truncate text-xs" title={o.monitor.url}>
            {#if o.monitor.url}{monitorBaseFromInstanceUrl(o.monitor.url) || o.monitor.url} · {describeMonitorState(monitorStatus)}{:else}none — no cycle history, FX or email{/if}
          </dd>
        </div>
        <div class="flex justify-between gap-3 sm:col-span-2 pt-2 border-t border-[var(--color-border-primary)]">
          <dt class="text-primary-500">Frontend version</dt>
          <dd class="font-mono text-primary-900">{__BUILD_VERSION__} · {shortSha(__BUILD_COMMIT__)} · {formatCommitDatetime(__BUILD_DEPLOYED__)}</dd>
        </div>
        {#if $principal}
          <div class="flex justify-between gap-3 sm:col-span-2 pt-2 border-t border-[var(--color-border-primary)]">
            <dt class="text-primary-500 shrink-0">Your principal</dt>
            <dd class="flex items-center gap-2 min-w-0">
              <span class="font-mono text-primary-900 truncate text-sm" title={$principal}>{$principal}</span>
              <button class="shrink-0 text-xs text-primary-500 hover:text-primary-800" onclick={copyPrincipal}>{copied ? 'Copied' : 'Copy'}</button>
            </dd>
          </div>
        {/if}
      </dl>
    </div>

    <div class="card p-5">
      <h2 class="text-sm font-semibold text-primary-800 mb-1">Your notification email</h2>
      <p class="text-xs text-primary-400 mb-4">The monitor emails operational notices (a treasury that cannot fund a top-up, withdrawn consent) to this address once you confirm it.</p>
      <form class="space-y-3" onsubmit={saveEmail}>
        <input type="email" class="input" autocomplete="email" placeholder="you@example.com" bind:value={email} />
        {#if o.email && email.trim() === o.email}
          <p class="text-xs {emailConfirmed ? 'text-emerald-700' : 'text-primary-600'}">
            {emailConfirmed ? 'Confirmed. Notices go to this address.' : emailConfirmed === false ? 'Not confirmed yet. Open the link sent to this address.' : 'No monitor: nothing is sent.'}
          </p>
        {/if}
        {#if emailNote}<p class="text-xs text-primary-600">{emailNote}</p>{/if}
        <div class="flex justify-end">
          <button type="submit" class="btn-primary btn-sm" disabled={savingEmail}>{savingEmail ? 'Saving…' : email.trim() ? 'Save' : 'Remove'}</button>
        </div>
      </form>
    </div>

    <div class="card p-5">
      <h2 class="text-sm font-semibold text-primary-800 mb-1">Orchestra settings</h2>
      {#if !canEdit}
        <p class="text-sm text-primary-500 bg-primary-50 rounded-lg px-4 py-3 mt-3">Changing these needs <span class="font-mono">orchestra.settings</span> on the orchestra.</p>
      {/if}
      <form class="space-y-4 mt-4" onsubmit={save}>
        <fieldset class="grid grid-cols-1 sm:grid-cols-2 gap-4" disabled={!canEdit}>
          <div><label class="label" for="name">Name</label><input id="name" class="input" bind:value={name} /></div>
          <div>
            <label class="label" for="currency">Display currency</label>
            <select id="currency" class="input" bind:value={currency}>
              {#each CURRENCIES as c (c)}<option value={c}>{c}</option>{/each}
            </select>
          </div>
          <div class="sm:col-span-2"><label class="label" for="description">Description</label><textarea id="description" class="input" rows="2" bind:value={description}></textarea></div>
          <div><label class="label" for="min">Top up below (TC)</label><input id="min" class="input" placeholder="0.5" bind:value={minTc} /></div>
          <div><label class="label" for="topup">Top-up amount (TC)</label><input id="topup" class="input" placeholder="1" bind:value={topupTc} /></div>
          <div class="sm:col-span-2">
            <label class="label" for="reserve">Treasury reserve (TC)</label>
            <input id="reserve" class="input" placeholder="2" bind:value={reserveTc} />
            <p class="text-xs text-primary-400 mt-1">Top-ups and sends never take the treasury below this. Sections, stands and canisters can override the top-up policy.</p>
          </div>
          <div class="sm:col-span-2">
            <label class="label" for="snapshots-keep">Snapshots to keep per canister</label>
            <input id="snapshots-keep" type="number" min="1" max="9" step="1" class="input w-24" bind:value={snapshotsKeep} />
            <p class="text-xs text-primary-400 mt-1">After each upgrade, release or snapshot, every canister keeps only its newest snapshots, whatever took them. Each one is billed as storage for the canister's full memory.</p>
          </div>
        </fieldset>
        <fieldset class="space-y-3 pt-4 border-t border-[var(--color-border-primary)]" disabled={!canEdit}>
          <h3 class="text-sm font-semibold text-primary-800">Monitor</h3>
          <p class="text-xs text-primary-400">Saving grants the monitor read access to the status of every canister the conductor controls.</p>
          <div class="flex gap-2">
            <input class="input" placeholder="https://service.ic-casals.tech" bind:value={hostedBase} />
            <button type="button" class="btn-secondary btn-sm shrink-0" onclick={lookUpService} disabled={!hostedBase.trim()}>Look up</button>
          </div>
          <div><label class="label" for="murl">Instance URL</label><input id="murl" class="input font-mono text-xs" bind:value={monitorUrl} /></div>
          <div><label class="label" for="mpr">Monitor principal</label><input id="mpr" class="input font-mono text-xs" bind:value={monitorPrincipal} /></div>
          {#if o.monitor.url}
            <div>
              <button type="button" class="btn-secondary btn-sm" onclick={rotateReadKey} disabled={rotating}>{rotating ? 'Rotating…' : 'Rotate read key'}</button>
              <p class="text-xs text-primary-400 mt-1">The monitor refuses reports about this conductor to anyone without the read key; readers of the whole orchestra get it from the conductor. {readKey ? 'Rotate it if it may have leaked.' : 'This conductor has none yet: rotate to make the first one.'}</p>
            </div>
          {/if}
          {#if monitorNote}<p class="text-xs text-primary-600">{monitorNote}</p>{/if}
        </fieldset>
        {#if canEdit}
          <div class="flex justify-end"><button type="submit" class="btn-primary btn-sm" disabled={saving}>{saving ? 'Saving…' : 'Save'}</button></div>
        {/if}
      </form>
    </div>

    <div class="card p-5">
      <h2 class="text-sm font-semibold text-primary-800 mb-1">Limits</h2>
      <p class="text-xs text-primary-400">What the treasury pays for when anyone but a controller of the conductor asks: its commanders, a stand's backend, an installer, the monitor. A section or a stand can have its own. A creation never takes the treasury under its reserve unless a controller asks.</p>
      {#if $isController !== true}
        <p class="text-sm text-primary-500 bg-primary-50 rounded-lg px-4 py-3 mt-3">Only a controller of the conductor changes the limits.</p>
      {/if}
      <form class="space-y-4 mt-4" onsubmit={saveLimits}>
        <fieldset class="grid grid-cols-1 sm:grid-cols-2 gap-4" disabled={$isController !== true}>
          <div>
            <label class="label" for="stand-canisters">Canisters on one stand</label>
            <input id="stand-canisters" type="number" min="0" step="1" class="input w-28" bind:value={standCanisters} />
            <p class="text-xs text-primary-400 mt-1">Default {o.limit_defaults.stand_canisters}.</p>
          </div>
          <div>
            <label class="label" for="stand-creations">Canisters one stand creates a day</label>
            <input id="stand-creations" type="number" min="0" step="1" class="input w-28" bind:value={standCreations} />
            <p class="text-xs text-primary-400 mt-1">Default {o.limit_defaults.stand_creations_per_day}; the day starts at midnight UTC.</p>
          </div>
          <div>
            <label class="label" for="canister-topups">Top-ups one canister gets a day</label>
            <input id="canister-topups" type="number" min="0" step="1" class="input w-28" bind:value={canisterTopups} />
            <p class="text-xs text-primary-400 mt-1">Default {o.limit_defaults.canister_topups_per_day}. A top-up counts by its size in the canister's own top-up amount (1 TC where it has none). When a canister reaches the limit, the Cycles page and the Activity log say so, and further top-ups of it are refused until midnight UTC.</p>
          </div>
          <div>
            <label class="label" for="addresses-kept">Notification addresses kept</label>
            <input id="addresses-kept" type="number" min="0" step="1" class="input w-28" bind:value={addressesKept} />
            <p class="text-xs text-primary-400 mt-1">Default {o.limit_defaults.notification_addresses}; for the whole orchestra. One per person who asks for notices.</p>
          </div>
        </fieldset>
        {#if $isController === true}
          <div class="flex justify-end"><button type="submit" class="btn-primary btn-sm" disabled={savingLimits}>{savingLimits ? 'Saving…' : 'Save limits'}</button></div>
        {/if}
      </form>
    </div>

    <SubnetWhitelistPanel whitelist={o.subnets} canEdit={canEditSubnets} onsaved={() => load()} />

    {#if Object.keys(o.contacts).length}
      <div class="card p-5">
        <h2 class="text-sm font-semibold text-primary-800 mb-3">Notification recipients
          <span class="font-normal text-primary-400">({Object.keys(o.contacts).length} of {o.limits.notification_addresses ?? '—'})</span></h2>
        <ul class="divide-y divide-[var(--color-border-primary)] text-sm">
          {#each Object.entries(o.contacts) as [who, address] (who)}
            <li class="flex justify-between items-center gap-3 py-2">
              <span class="font-mono text-xs text-primary-600 truncate" title={who}>{controllerLabel(who, labels).display}</span>
              <span class="text-primary-900 truncate" title={address}>{address}</span>
              {#if $isController === true}
                <button class="btn-secondary btn-sm shrink-0" disabled={removing === who} onclick={() => removeContact(who)}>{removing === who ? 'Removing…' : 'Remove'}</button>
              {/if}
            </li>
          {/each}
        </ul>
      </div>
    {/if}
  {/if}
</div>
