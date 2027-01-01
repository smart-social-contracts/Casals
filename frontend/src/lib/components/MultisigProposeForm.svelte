<script lang="ts">
  import { controllersToMergeAgainst, listChange, LiveReads, parsePrincipalLines, setBoxText } from '$lib/controllerMerge';
  import { confirmationFor, confirms, proposeRefusal, whenItRuns } from '$lib/committeePropose';
  import type { ApprovalView } from '$lib/approvalView';
  import { multisigActionView, type MultisigViewContext } from '$lib/multisigActionViews';
  import ApprovalViewBlocks from '$lib/components/ApprovalViewBlocks.svelte';
  import { readCallError } from '$lib/callError';
  import type { Identity } from '@dfinity/agent';
  import { backendCanisterId, loadView, orchestraGet, wasmList, type OrchestraView as Tree, type Wasm } from '$lib/api';
  import { bundleHash as hashBundle } from '$lib/bundle';
  import { listStore } from '$lib/wasmStoreClient';
  import { defaultNamespaceFor, knownContentNamespaces, namespaceOk, propsHash } from '$lib/contentDeploy';
  import { isFrontend } from '$lib/orchestraList';
  import { get } from 'svelte/store';
  import { identity } from '$lib/auth';
  import { resolveCanisterControllers } from '$lib/controllerAccess';
  import {
    buildMultisigAction,
    multisigListSigners,
    multisigPropose,
    type MultisigActionType,
  } from '$lib/multisigClient';
  import { BATON_CAPABILITIES, batonListCommanders } from '$lib/batonClient';
  import { batonForStand } from '$lib/orchestraGovernance';
  import { findStandForCanister } from '$lib/orchestrationNav';
  import { catalogForTarget, defaultInstallArg, pathUnderNamespace, storeKey } from '$lib/wasmStorePath';

  interface Props {
    canisterId: string;
    tree?: Tree | null;
    defaultExpirySecs?: number;
    compact?: boolean;
    /** The caller's pending, unexpired proposals on this committee, when the page knows them. */
    openProposalsByMe?: number;
    onsuccess?: (proposalId: bigint) => void | Promise<void>;
  }

  let {
    canisterId,
    tree = null,
    defaultExpirySecs = 604800,
    compact = false,
    openProposalsByMe = 0,
    onsuccess,
  }: Props = $props();

  let open = $state(false);
  // The fields show once the canister list is in: resetting them later would wipe what was typed meanwhile.
  let preparing = $state(false);
  let openToken = 0;
  let actionType = $state<MultisigActionType>('SetCanisterControllers');
  let busy = $state(false);
  let error = $state('');
  let loadedTree = $state<Tree | null>(null);

  let targetCanister = $state('');
  let controllersText = $state('');
  let addSigners = $state('');
  let removeSigners = $state('');
  let newThreshold = $state('');
  let batonId = $state('');
  let commander = $state('');
  // The capabilities an added commander gets: the proposer ticks them, none is preselected.
  let commanderCaps = $state<Record<string, boolean>>({});
  let standName = $state('');
  let destroyIdsText = $state('');

  let liveControllers = $state<string[]>([]);
  let controllersLoading = $state(false);
  let controllersError = $state('');
  let knownControllersText = $state('');
  // Only the newest read, for the canister selected now, reaches the form.
  const reads = new LiveReads();

  // What will be sent, built once and shown before it is: Send sends this very action, and the fields stay hidden
  // until the proposer goes back to them.
  interface Review {
    action: Record<string, unknown>;
    view: ApprovalView;
    /** For a controller change: what it changes against the list read just now, or why that could not be said. */
    change: { added: string[]; removed: string[] } | null;
    changeNote: string;
    /** What the proposer types before Send, for an action that destroys or changes who controls or signs; else null. */
    confirm: string | null;
    /** When sending runs the action: at once if the proposer's own approval meets the committee's threshold. */
    runs: string;
  }
  // Raw: the action is kept exactly as built (not proxied), and only replaced whole.
  let review = $state.raw<Review | null>(null);
  let confirmTyped = $state('');

  // Upgrade canister: catalog + store come from Casals; the committee only
  // streams what an operator already authorized.
  let catalog = $state<Wasm[]>([]);
  let catalogLoading = $state(false);
  let storeId = $state('');
  let wasmKey = $state('');

  // Deploy frontend bundle: the committee asks the conductor (`content_deploy`)
  // to ship a store namespace to a frontend; the store's bundle hash is pinned.
  let bundleNamespace = $state('');
  let bundleHash = $state('');
  let bundleProps = $state('');
  let bundleFiles = $state(0);
  let bundleReading = $state(false);
  let bundleError = $state('');
  interface CanisterOption {
    id: string;
    label: string;
    controllers?: string[];
    /** true / false from the tree's cached controllers; undefined when unknown. */
    controlled?: boolean;
    wasm_key?: string;
    wasm_hash?: string;
  }

  function isSelf(p: string): boolean {
    return p.toLowerCase() === canisterId.toLowerCase();
  }

  const canisterOptions = $derived.by((): CanisterOption[] => {
    const src = loadedTree ?? tree;
    if (!src) return [];
    const out: CanisterOption[] = [];
    for (const sec of src.sections) {
      for (const stand of sec.stands) {
        for (const c of stand.canisters) {
          if (!c.canister_id) continue;
          const ctrls = c.controllers;
          out.push({
            id: c.canister_id,
            label: c.name,
            controllers: ctrls,
            controlled: ctrls && ctrls.length ? ctrls.some(isSelf) : undefined,
            wasm_key: c.wasm,
            wasm_hash: c.wasm_hash,
          });
        }
      }
    }
    return out;
  });

  const isBundleAction = $derived(actionType === 'DeployBundle');
  const allRows = $derived((loadedTree ?? tree)?.orchestra.canisters ?? []);
  const bundleNamespaces = $derived(knownContentNamespaces(allRows));
  const bundleTargets = $derived(allRows.filter((c) => isFrontend(c)).map((c) => canisterOptions.find((o) => o.id === c.canister_id)!).filter(Boolean));

  async function readBundle() {
    bundleHash = bundleProps = '';
    bundleFiles = 0;
    bundleError = '';
    const ns = bundleNamespace.trim();
    if (!ns || !namespaceOk(ns)) return;
    bundleReading = true;
    try {
      const keys = await listStore(storeId || (await orchestraGet()).store_id, storeKey(ns, ''));
      const files = Object.fromEntries(Object.entries(keys).flatMap(([k, sha]) => {
        const path = pathUnderNamespace(k, ns);
        return path && !path.startsWith('.casals-') ? [[path, sha] as const] : [];
      }));
      bundleFiles = Object.keys(files).length;
      if (!bundleFiles) bundleError = 'The store holds nothing under this namespace — upload the bundle first (Artifacts → Upload).';
      else [bundleProps, bundleHash] = [propsHash(keys, ns), await hashBundle(files)];
    } catch (e: unknown) {
      bundleError = e instanceof Error ? e.message : String(e);
    } finally {
      bundleReading = false;
    }
  }

  async function syncBundleTarget() {
    if (!isBundleAction) return;
    await ensureTree();
    if (!bundleTargets.some((o) => o.id === targetCanister)) targetCanister = bundleTargets[0]?.id ?? '';
    const name = canisterOptions.find((o) => o.id === targetCanister)?.label ?? '';
    bundleNamespace = defaultNamespaceFor(allRows, name);
    await readBundle();
  }

  const isControllerAction = $derived(
    actionType === 'SetCanisterControllers' ||
      actionType === 'AddCanisterControllers' ||
      actionType === 'RemoveCanisterControllers',
  );
  const isUpgradeAction = $derived(actionType === 'UpgradeCanister');
  /** Actions that call the IC management canister: the committee must be a controller. */
  const needsControl = $derived(isControllerAction || isUpgradeAction);

  /** Targets the committee can act on via the management canister (unknown = allowed, checked at submit). */
  const controlledOptions = $derived(canisterOptions.filter((o) => o.controlled !== false));
  const uncontrolledOptions = $derived(canisterOptions.filter((o) => o.controlled === false));

  const selectedOption = $derived(canisterOptions.find((o) => o.id === targetCanister));
  const upgradeTargets = $derived(controlledOptions.filter((o) => !isSelf(o.id)));
  // Strict: same family as the target, else same type — never the whole catalog
  // for a known target. A wrong module is rolled back by the IC when its
  // post_upgrade traps, but it should not be one click away.
  const wasmOptions = $derived(
    selectedOption ? catalogForTarget(selectedOption, catalog) : catalog,
  );
  const selectedWasm = $derived(wasmOptions.find((w) => w.key === wasmKey));

  const cachedControllers = $derived.by(() => {
    const src = loadedTree ?? tree;
    if (!src || !targetCanister) return [];
    for (const sec of src.sections) {
      for (const stand of sec.stands) {
        for (const c of stand.canisters) {
          if (c.canister_id === targetCanister) {
            return c.controllers ?? [];
          }
        }
      }
    }
    return [];
  });

  // What the form shows as the canister's controllers: the list read from the IC, else Casals' record while that read
  // runs (marked as such), else what the proposer pasted. A proposal is merged only against a live or pasted list.
  const currentControllers = $derived.by(() => {
    if (liveControllers.length) return liveControllers;
    if (cachedControllers.length) return cachedControllers;
    return parsePrincipalLines(knownControllersText);
  });

  const showKnownControllersInput = $derived(
    (actionType === 'AddCanisterControllers' ||
      actionType === 'RemoveCanisterControllers') &&
      (controllersError ||
        (!controllersLoading && !liveControllers.length)),
  );

  const submitDisabled = $derived(
    busy ||
      (controllersLoading && isControllerAction) ||
      (isUpgradeAction && (catalogLoading || !selectedWasm || !storeId || !targetCanister)),
  );

  function patchTreeControllers(canisterId: string, controllers: string[]) {
    if (!loadedTree) return;
    loadedTree = {
      ...loadedTree,
      sections: loadedTree.sections.map((sec) => ({
        ...sec,
        stands: sec.stands.map((stand) => ({
          ...stand,
          canisters: stand.canisters.map((c) =>
            c.canister_id === canisterId ? { ...c, controllers } : c,
          ),
        })),
      })),
    };
  }

  function clearControllerFetchState() {
    reads.drop();
    liveControllers = [];
    controllersLoading = false;
    controllersError = '';
    knownControllersText = '';
  }

  async function loadLiveControllers() {
    if (!isControllerAction || !targetCanister) {
      clearControllerFetchState();
      return;
    }

    const read = reads.begin(targetCanister);
    controllersLoading = true;
    controllersError = '';
    liveControllers = [];
    if (actionType === 'SetCanisterControllers') controllersText = '';

    try {
      const list = await resolveCanisterControllers(read.target, get(identity));
      if (!reads.counts(read, targetCanister)) return;
      liveControllers = list;
      if (list.length) {
        patchTreeControllers(read.target, list);
      }
      if (actionType === 'SetCanisterControllers') controllersText = setBoxText(list);
    } catch (e: unknown) {
      if (!reads.counts(read, targetCanister)) return;
      controllersError = e instanceof Error ? e.message : String(e);
      liveControllers = [];
    } finally {
      if (reads.counts(read, targetCanister)) controllersLoading = false;
    }
  }

  function syncControllersTextForAction() {
    if (actionType === 'SetCanisterControllers') {
      controllersText = setBoxText(liveControllers);
    } else if (
      actionType === 'AddCanisterControllers' ||
      actionType === 'RemoveCanisterControllers'
    ) {
      controllersText = '';
    }
  }

  async function ensureCatalog() {
    if (catalog.length && storeId) return;
    catalogLoading = true;
    try {
      const [wasms, o] = await Promise.all([wasmList().catch(() => [] as Wasm[]), orchestraGet().catch(() => null)]);
      catalog = wasms;
      storeId = o?.store_id ?? '';
    } finally {
      catalogLoading = false;
    }
  }

  function syncWasmKey() {
    if (!isUpgradeAction) return;
    const current = (selectedOption?.wasm_key || '').trim();
    wasmKey = wasmOptions.some((w) => w.key === current) ? current : wasmOptions[0]?.key ?? '';
  }

  /** Controller and upgrade actions default to a canister the committee controls; a canister to destroy, to none. */
  function pickDefaultTarget() {
    if (actionType === 'DestroyCanister') {
      targetCanister = '';
      return;
    }
    const pool = isUpgradeAction ? upgradeTargets : needsControl ? controlledOptions : canisterOptions;
    if (!pool.some((o) => o.id === targetCanister)) {
      targetCanister = pool[0]?.id ?? '';
    }
  }

  async function onActionTypeChange() {
    const before = targetCanister;
    pickDefaultTarget();
    // A list read for the canister selected before is not this canister's.
    if (targetCanister !== before) clearControllerFetchState();
    syncControllersTextForAction();
    if (isBundleAction) {
      clearControllerFetchState();
      await syncBundleTarget();
      return;
    }
    if (isUpgradeAction) {
      clearControllerFetchState();
      await ensureCatalog();
      syncWasmKey();
      return;
    }
    if (isControllerAction) {
      await loadLiveControllers();
    } else {
      clearControllerFetchState();
    }
  }

  async function onCanisterChange() {
    // Nothing of the canister selected before stays: its live list, a pasted list, or the Set box filled from them.
    clearControllerFetchState();
    syncControllersTextForAction();
    if (isBundleAction) {
      await syncBundleTarget();
      return;
    }
    if (isUpgradeAction) {
      syncWasmKey();
      return;
    }
    await loadLiveControllers();
  }

  async function ensureTree() {
    if (loadedTree ?? tree) return loadedTree ?? tree;
    loadedTree = await loadView().catch(() => null);
    return loadedTree;
  }

  function multisigControlsTarget(controllers: string[]): boolean {
    return controllers.some((c) => c.toLowerCase() === canisterId.toLowerCase());
  }

  function multisigNotControllerError(controllers: string[]): Error {
    const treeSrc = loadedTree ?? tree;
    const standLoc = findStandForCanister(treeSrc, targetCanister);
    const standBaton = standLoc ? batonForStand(treeSrc, standLoc.stand) : null;
    const controllerList = controllers.length ? controllers.join(', ') : 'unknown';

    const call = isUpgradeAction ? '`install_chunked_code`' : '`update_settings`';
    let message =
      `This committee is not an IC controller of the target, so ${call} will fail. ` +
      `Current controllers: ${controllerList}.`;

    if (standBaton?.canister_id) {
      const batonLabel = standBaton.name
        ? `${standBaton.canister_id} (${standBaton.name})`
        : standBaton.canister_id;
      message += isUpgradeAction
        ? ` This stand is handed to baton ${batonLabel}: upgrade it from the stand page (Baton managed upgrade),` +
          ' or bump the version in the sheet and let `casals up` file the Baton proposal for the committee to approve.'
        : ` After baton hand-off, this stand is controlled by baton ${batonLabel}.` +
          ' Add this committee via an existing controller first, or use that controller directly.';
    }

    return new Error(message);
  }

  /** The canister's controllers read from the IC now, else the pasted list; never Casals' cached record. */
  async function resolveControllersForSubmit(id: Identity) {
    let live: string[] | null = null;
    try {
      live = await resolveCanisterControllers(targetCanister, id);
      liveControllers = live;
      if (live.length) patchTreeControllers(targetCanister, live);
    } catch {
      live = null;
    }
    return { base: controllersToMergeAgainst(live, knownControllersText), live: live && live.length ? live : null };
  }

  function resetFields() {
    error = '';
    review = null;
    targetCanister = '';
    pickDefaultTarget();
    wasmKey = '';
    controllersText = '';
    addSigners = '';
    removeSigners = '';
    newThreshold = '';
    batonId = '';
    commander = '';
    commanderCaps = {};
    standName = '';
    destroyIdsText = '';
    clearControllerFetchState();
    syncControllersTextForAction();
  }

  async function toggle() {
    if (busy) return;
    open = !open;
    const token = ++openToken;
    if (open) {
      preparing = true;
      await ensureTree();
      if (token !== openToken) return;
      resetFields();
      preparing = false;
      await loadLiveControllers();
    } else {
      review = null;
      clearControllerFetchState();
    }
  }

  /** What the review compares the action with: the same context the proposal's page gives its approvers. */
  function viewContext(now: Pick<MultisigViewContext, 'signers' | 'threshold' | 'batonCommanders'> = {}): MultisigViewContext {
    return {
      conductorId: backendCanisterId(),
      storeId: storeId || (loadedTree ?? tree)?.orchestra.store_id || undefined,
      canisters: allRows,
      wasms: catalog.length ? catalog : undefined,
      ...now,
    };
  }

  /** Builds the action from the fields and shows it; nothing is sent until the proposer sends what is shown. */
  async function prepare(event: Event) {
    event.preventDefault();
    error = '';
    const id = get(identity);
    if (!id) {
      error = 'Login required';
      return;
    }
    busy = true;
    try {
      let controllers = currentControllers;
      let live: string[] | null = null;
      if (needsControl) {
        ({ base: controllers, live } = await resolveControllersForSubmit(id));
        if (!multisigControlsTarget(controllers)) {
          throw multisigNotControllerError(controllers);
        }
      }
      if (isUpgradeAction && !selectedWasm) {
        throw new Error('Pick a WASM from the catalog');
      }

      const action = buildMultisigAction(actionType, {
        store: storeId,
        store_key: selectedWasm
          ? selectedWasm.path
          : '',
        sha256: selectedWasm?.sha256 ?? '',
        arg: selectedWasm
          ? defaultInstallArg({ key: selectedWasm.key, kind: selectedWasm.kind, wasm_type: selectedWasm.type }, {
              wasm_key: selectedOption?.wasm_key,
            })
          : undefined,
        wasm_memory_keep: selectedWasm?.memory_keep === 'true',
        add_signers: addSigners,
        remove_signers: removeSigners,
        new_threshold: newThreshold,
        target_canister: targetCanister,
        controllers: controllersText,
        current_controllers: controllers.join('\n'),
        baton_id: batonId,
        commander,
        capabilities: BATON_CAPABILITIES.filter((c) => commanderCaps[c]).join('\n'),
        policy_json: '{}',
        add_controllers: '',
        remove_controllers: '',
        casals_backend: backendCanisterId(),
        target_name: selectedOption?.label ?? '',
        namespace: bundleNamespace,
        bundle_sha256: bundleHash,
        props_sha256: bundleProps,
        stand: standName,
        canister_id: targetCanister,
        // Only the ids typed: an empty list is refused, never filled with another field's canister.
        canister_ids: destroyIdsText,
      });
      // What the committee refuses is said before sending, in its own words; it checks again either way.
      const refused = proposeRefusal(action as Record<string, unknown>, { openByMe: openProposalsByMe });
      if (refused) throw new Error(refused);
      let change: Review['change'] = null;
      let changeNote = '';
      const sent = (action as { SetCanisterControllers?: { controllers?: { toText(): string }[] } }).SetCanisterControllers;
      if (sent) {
        const after = (sent.controllers ?? []).map((p) => p.toText());
        if (live) change = listChange(live, after);
        else changeNote = 'The canister\'s list could not be read from the Internet Computer just now, so this is not compared with it: the list above replaces whatever the canister has when the proposal runs.';
      }
      // The committee and, for a commander change, the Baton as they are now: unread, the view says so.
      const now: Pick<MultisigViewContext, 'signers' | 'threshold' | 'batonCommanders'> = {};
      let threshold: number | null = null;
      try {
        const row = await multisigListSigners(canisterId);
        threshold = row.threshold;
        now.signers = row.signers;
        now.threshold = row.threshold;
      } catch {
        threshold = null;
      }
      const baton = batonId.trim();
      if ((actionType === 'AddCommander' || actionType === 'RemoveCommander') && baton) {
        try {
          now.batonCommanders = { [baton]: await batonListCommanders(baton) };
        } catch {
          // left out: the review says the Baton's commanders could not be read
        }
      }
      const nameOf = (id: string) => allRows.find((c) => c.canister_id === id)?.name ?? '';
      confirmTyped = '';
      review = {
        action,
        view: multisigActionView(action, viewContext(now)),
        change,
        changeNote,
        confirm: confirmationFor(action as Record<string, unknown>, nameOf),
        runs: whenItRuns(threshold),
      };
    } catch (e: unknown) {
      // A refusal traps in the committee: its sentence, without the replica's wrapping.
      error = readCallError(e instanceof Error ? e.message : String(e)).reason;
    } finally {
      busy = false;
    }
  }

  /** Sends the action the review shows, as it was built. */
  async function send() {
    if (!review) return;
    error = '';
    if (!confirms(confirmTyped, review.confirm)) {
      error = `Type ${review.confirm} to confirm`;
      return;
    }
    const id = get(identity);
    if (!id) {
      error = 'Login required';
      return;
    }
    busy = true;
    try {
      const proposalId = await multisigPropose(canisterId, review.action, id);
      open = false;
      review = null;
      await onsuccess?.(proposalId);
    } catch (e: unknown) {
      error = readCallError(e instanceof Error ? e.message : String(e)).reason;
    } finally {
      busy = false;
    }
  }
</script>

<div class="relative">
  <button class={compact ? 'btn-ghost btn-sm' : 'btn-primary btn-sm'} type="button" onclick={toggle}>
    {open ? 'Cancel' : 'Propose'}
  </button>

  {#if open && preparing}
    <p class="absolute right-0 top-full z-20 mt-2 w-[min(100vw-2rem,22rem)] rounded-lg border border-[var(--color-border-primary)] bg-white p-3 shadow-lg text-sm text-primary-400">
      Loading…
    </p>
  {:else if open && review}
    <div
      class="absolute right-0 top-full z-20 mt-2 w-[min(100vw-2rem,40rem)] max-h-[80vh] overflow-y-auto rounded-lg border border-[var(--color-border-primary)] bg-white p-3 shadow-lg space-y-3"
      role="dialog"
      aria-label="Review the proposal before sending it"
    >
      <div class="space-y-1">
        <p class="text-sm font-medium text-primary-900">{review.view.summary}</p>
        {#if review.view.blurb}
          <p class="text-xs text-primary-600">{review.view.blurb}</p>
        {/if}
        <p class="text-xs text-[var(--color-text-secondary)]">This is the proposal as it will be sent, field by field, as its approvers will see it.</p>
      </div>
      <ApprovalViewBlocks view={review.view} before="sending" />
      {#if review.change}
        <p class="text-xs text-primary-800 break-all">
          Against the list read from the Internet Computer just now:
          adds {review.change.added.join(', ') || 'none'}; removes {review.change.removed.join(', ') || 'none'}.
        </p>
      {:else if review.changeNote}
        <p class="text-xs text-amber-800">{review.changeNote}</p>
      {/if}
      <p class="text-xs font-medium text-primary-900">{review.runs}</p>
      {#if review.confirm !== null}
        <label class="block space-y-1">
          <span class="label">Type <span class="font-mono">{review.confirm}</span> to confirm</span>
          <input class="input text-sm font-mono w-full" bind:value={confirmTyped} autocomplete="off" spellcheck="false" />
        </label>
      {/if}
      {#if error}
        <p class="text-xs text-red-700">{error}</p>
      {/if}
      <div class="flex gap-2">
        <button type="button" class="btn-ghost btn-sm" disabled={busy} onclick={() => { review = null; error = ''; confirmTyped = ''; }}>Back</button>
        <button type="button" class="btn-primary btn-sm flex-1" disabled={busy || !confirms(confirmTyped, review.confirm)} onclick={send}>
          {busy ? 'Sending…' : 'Send proposal'}
        </button>
      </div>
    </div>
  {:else if open}
    <form
      class="absolute right-0 top-full z-20 mt-2 w-[min(100vw-2rem,22rem)] rounded-lg border border-[var(--color-border-primary)] bg-white p-3 shadow-lg space-y-2"
      onsubmit={prepare}
    >
      <label class="label" for="ms-type">Action</label>
      <select
        id="ms-type"
        class="input text-sm"
        bind:value={actionType}
        onchange={onActionTypeChange}
      >
        <option value="SetCanisterControllers">Set controllers</option>
        <option value="AddCanisterControllers">Add controllers</option>
        <option value="RemoveCanisterControllers">Remove controllers</option>
        <option value="UpgradeCanister">Upgrade canister</option>
        <option value="DeployBundle">Deploy frontend bundle</option>
        <option value="ManageSigners">Manage signers</option>
        <option value="AddCommander">Add baton commander</option>
        <option value="RemoveCommander">Remove baton commander</option>
        <option value="DestroyStand">Destroy stand</option>
        <option value="DestroyCanister">Destroy canister</option>
        <option value="DestroyCanisters">Destroy canisters (batch)</option>
      </select>

      {#if needsControl}
        {@const pool = isUpgradeAction ? upgradeTargets : controlledOptions}
        <label class="label" for="ms-target">Canister</label>
        {#if canisterOptions.length}
          <select
            id="ms-target"
            class="input text-xs font-mono"
            bind:value={targetCanister}
            onchange={onCanisterChange}
          >
            {#each pool as opt (opt.id)}
              <option value={opt.id}>
                {opt.label}{opt.controlled === undefined ? ' (controllers unknown)' : ''}
              </option>
            {/each}
            {#if uncontrolledOptions.length}
              <optgroup label="Not controlled by this committee">
                {#each uncontrolledOptions as opt (opt.id)}
                  <option value={opt.id} disabled>{opt.label}</option>
                {/each}
              </optgroup>
            {/if}
          </select>
          {#if !pool.length}
            <p class="text-xs text-[var(--color-text-secondary)]">
              This committee is not an IC controller of any canister in the orchestra. Stands handed to
              a Baton are upgraded through that Baton; add the committee as a controller first for the rest.
            </p>
          {:else if uncontrolledOptions.length}
            <p class="text-xs text-[var(--color-text-secondary)]">
              Greyed-out canisters have other controllers (usually a stand Baton), so the committee cannot
              act on them directly.
            </p>
          {/if}
        {:else}
          <input
            id="ms-target"
            class="input text-xs font-mono"
            bind:value={targetCanister}
            placeholder="aaaaa-aa"
            onchange={onCanisterChange}
          />
        {/if}
      {/if}

      {#if isBundleAction}
        <label class="label" for="ms-bundle-target">Frontend</label>
        {#if bundleTargets.length}
          <select id="ms-bundle-target" class="input text-xs font-mono" bind:value={targetCanister} onchange={onCanisterChange}>
            {#each bundleTargets as opt (opt.id)}
              <option value={opt.id}>{opt.label}</option>
            {/each}
          </select>
        {:else}
          <p class="text-xs text-red-700">No frontend (asset canister) in the orchestra.</p>
        {/if}
        <label class="label" for="ms-bundle-ns">Store namespace</label>
        <input id="ms-bundle-ns" class="input text-xs font-mono" list="ms-bundle-namespaces" bind:value={bundleNamespace} onchange={readBundle} placeholder="frontend/<app>-assets/main" />
        <datalist id="ms-bundle-namespaces">
          {#each bundleNamespaces as ns (ns)}<option value={ns}></option>{/each}
        </datalist>
        {#if bundleReading}
          <p class="text-xs text-[var(--color-text-secondary)]">Reading the store…</p>
        {:else if bundleError}
          <p class="text-xs text-amber-700">{bundleError}</p>
        {:else if bundleHash}
          <p class="text-xs text-[var(--color-text-secondary)] font-mono break-all">
            Store bundle {bundleFiles} file(s) · {bundleHash} · headers {bundleProps}
          </p>
          <p class="text-xs text-[var(--color-text-secondary)]">
            On approval the committee calls the conductor's <span class="font-mono">content_deploy</span>; the conductor writes this
            bundle into the frontend in rounds, refusing if the store changed meanwhile.
          </p>
        {/if}
      {/if}

      {#if isUpgradeAction}
        <label class="label" for="ms-wasm">WASM (authorized catalog)</label>
        {#if catalogLoading}
          <p class="text-xs text-[var(--color-text-secondary)]">Loading catalog…</p>
        {:else if wasmOptions.length}
          <select id="ms-wasm" class="input text-xs font-mono" bind:value={wasmKey}>
            {#each wasmOptions as w (w.key)}
              <option value={w.key}>{w.key} · {w.sha256.slice(0, 8)}</option>
            {/each}
          </select>
        {:else}
          <p class="text-xs text-red-700">
            No authorized WASM matches this canister's family or type. Upload and authorize one on the
            WASMs page first.
          </p>
        {/if}
        {#if selectedOption}
          <p class="text-xs text-[var(--color-text-secondary)] font-mono break-all">
            Now: {selectedOption.wasm_key || '—'}
            {selectedOption.wasm_hash ? ` · ${selectedOption.wasm_hash.slice(0, 8)}` : ''}
          </p>
        {/if}
        {#if selectedWasm}
          <p class="text-xs text-[var(--color-text-secondary)]">
            The committee streams {selectedWasm.path}
            from the WASM store into the target and installs it in upgrade mode, pinned to
            sha256 {selectedWasm.sha256.slice(0, 12)}…
            {selectedWasm.memory_keep === 'true' ? ' (Motoko: main memory kept).' : '.'}
            {#if !storeId}
              <span class="text-red-700">WASM store id unknown — run `casals up` first.</span>
            {/if}
          </p>
        {/if}
      {/if}

      {#if isControllerAction}
        <p class="label">Current controllers</p>
        {#if liveControllers.length}
          <p class="text-xs text-[var(--color-text-secondary)]">Read from the Internet Computer just now.</p>
        {:else if cachedControllers.length}
          <p class="text-xs text-amber-800">
            Casals' record, which can be out of date: shown only, never used.
            {actionType === 'SetCanisterControllers'
              ? 'The list below is filled from the Internet Computer once it is read.'
              : 'Add and Remove are merged against the list read from the Internet Computer when you review.'}
          </p>
        {/if}
        {#if controllersLoading}
          <p class="text-xs text-[var(--color-text-secondary)]">Loading current controllers…</p>
        {/if}
        {#if controllersError}
          <p class="text-xs text-red-700">{controllersError}</p>
        {/if}
        {#if cachedControllers.length || liveControllers.length}
          <ul class="rounded border border-[var(--color-border-primary)] bg-[var(--color-bg-secondary)] px-2 py-1 space-y-0.5 max-h-24 overflow-y-auto">
            {#each currentControllers as ctrl (ctrl)}
              <li class="text-xs font-mono break-all">{ctrl}</li>
            {/each}
          </ul>
        {:else if actionType === 'SetCanisterControllers' && !controllersLoading}
          <p class="text-xs text-[var(--color-text-secondary)]">
            Could not determine current controllers. You can still use Set controllers.
          </p>
        {/if}
        {#if showKnownControllersInput}
          <label class="label" for="ms-known-ctls">Current controllers (one per line)</label>
          <textarea
            id="ms-known-ctls"
            class="input text-xs font-mono min-h-[72px]"
            bind:value={knownControllersText}
          ></textarea>
          <p class="text-xs text-[var(--color-text-secondary)]">
            The live list could not be read. Paste the canister's controllers as they are now, so Add/Remove can merge; or use Set controllers.
          </p>
        {/if}

        {#if actionType === 'SetCanisterControllers'}
          <label class="label" for="ms-ctls">Controllers after (the whole list, one per line)</label>
          <textarea
            id="ms-ctls"
            class="input text-xs font-mono min-h-[72px]"
            bind:value={controllersText}
            readonly={controllersLoading}
            placeholder={controllersLoading ? 'Reading the list from the Internet Computer…' : 'One principal per line'}
          ></textarea>
          {#if !controllersLoading && !liveControllers.length}
            <p class="text-xs text-[var(--color-text-secondary)]">
              The canister's list could not be read, so nothing is filled in: type the whole list it should have.
            </p>
          {/if}
        {:else if actionType === 'AddCanisterControllers'}
          <label class="label" for="ms-add-ctls">Principals to add (one per line)</label>
          <textarea id="ms-add-ctls" class="input text-xs font-mono min-h-[72px]" bind:value={controllersText}></textarea>
        {:else}
          <label class="label" for="ms-rem-ctls">Principals to remove (one per line)</label>
          <textarea id="ms-rem-ctls" class="input text-xs font-mono min-h-[72px]" bind:value={controllersText}></textarea>
        {/if}
      {:else if isUpgradeAction}
        <!-- fields rendered above -->
      {:else if actionType === 'ManageSigners'}
        <label class="label" for="ms-add">Add signers</label>
        <textarea id="ms-add" class="input text-xs font-mono min-h-[56px]" bind:value={addSigners}></textarea>
        <label class="label" for="ms-rem">Remove signers</label>
        <textarea id="ms-rem" class="input text-xs font-mono min-h-[56px]" bind:value={removeSigners}></textarea>
        <label class="label" for="ms-th">New threshold</label>
        <input id="ms-th" class="input text-sm" type="number" min="1" bind:value={newThreshold} placeholder="optional" />
      {:else if actionType === 'DestroyStand'}
        <label class="label" for="ms-stand">Stand name</label>
        <input id="ms-stand" class="input text-sm" bind:value={standName} placeholder="stand name" />
      {:else if actionType === 'DestroyCanister'}
        <label class="label" for="ms-destroy-target">Canister</label>
        {#if canisterOptions.length}
          <select id="ms-destroy-target" class="input text-xs font-mono" bind:value={targetCanister}>
            <option value="" disabled>Choose the canister to destroy</option>
            {#each canisterOptions as opt (opt.id)}
              <option value={opt.id}>{opt.label}</option>
            {/each}
          </select>
        {:else}
          <input id="ms-destroy-target" class="input text-xs font-mono" bind:value={targetCanister} placeholder="aaaaa-aa" />
        {/if}
      {:else if actionType === 'DestroyCanisters'}
        <label class="label" for="ms-destroy-ids">Canister ids (one per line)</label>
        <textarea
          id="ms-destroy-ids"
          class="input text-xs font-mono min-h-[72px]"
          bind:value={destroyIdsText}
          placeholder="aaaaa-aa&#10;bbbbb-bb"
        ></textarea>
      {:else}
        <label class="label" for="ms-baton">Baton id</label>
        <input id="ms-baton" class="input text-xs font-mono" bind:value={batonId} placeholder="aaaaa-aa" />
        <label class="label" for="ms-cmd">Commander</label>
        <input id="ms-cmd" class="input text-xs font-mono" bind:value={commander} placeholder="aaaaa-aa" />
        {#if actionType === 'AddCommander'}
          <p class="label">Capabilities</p>
          <div class="space-y-1">
            {#each BATON_CAPABILITIES as cap (cap)}
              <label class="flex items-center gap-2 text-xs font-mono">
                <input type="checkbox" bind:checked={commanderCaps[cap]} />
                {cap}
              </label>
            {/each}
          </div>
          <p class="text-xs text-[var(--color-text-secondary)]">
            A principal that is a commander of this Baton already is replaced: its capabilities become these, and its
            approval weighs 1. The review shows what it has now.
          </p>
        {/if}
      {/if}

      {#if error}
        <p class="text-xs text-red-700">{error}</p>
      {/if}

      <button type="submit" class="btn-primary btn-sm w-full" disabled={submitDisabled}>
        {busy ? 'Preparing…' : 'Review'}
      </button>
    </form>
  {/if}
</div>