<script lang="ts">
  import { onDestroy, onMount, untrack } from 'svelte';
  import { fade, scale } from 'svelte/transition';
  import { get } from 'svelte/store';
  import { canDo, identity } from '$lib/auth';
  import { wasmAuthorize, wasmUploadBegin, wasmUploadEndFile } from '$lib/api';
  import {
    formatBytes,
    isWasmModule,
    parseWasmFilename,
    readWasmBytes,
    sha256Hex,
    storeKey,
    uploadToStore,
    wasmStorePath,
    WASM_NAMESPACE,
  } from '$lib/wasmStoreClient';
  import { upgradeMemoryKeepForWasm } from '$lib/wasmStorePath';
  import { inferWasmType } from '$lib/canisterTypes';
  import { SLOW_AFTER_SECS, duration, secondsLeft, stepSeconds, stepState, type StepRow, type StepTimes } from '$lib/uploadSteps';
  import StepList from './StepList.svelte';

  interface Props {
    /** Authorize an existing store file instead of uploading a new one. */
    existing?: { path: string; sha256: string; size: number } | null;
    /** The file to upload, when there is no `existing`. */
    file?: File;
    ondone?: () => void;
    oncancel?: () => void;
  }

  let { existing = null, file, ondone, oncancel }: Props = $props();

  // The parent mounts a fresh modal per open, so the initial `existing` is
  // deliberately what seeds the form.
  const initial = untrack(() => existing);

  type Phase = 'pick' | 'hashing' | 'ready' | 'uploading' | 'verifying' | 'authorize' | 'done';

  let phase = $state<Phase>(initial ? 'authorize' : 'pick');
  let error = $state('');
  let bytes = $state.raw<Uint8Array | null>(null);
  let localSha = $state('');
  let progress = $state({ sent: 0, total: 0, chunks: 0, chunksDone: 0 });
  let log = $state<string[]>([]);

  // Catalog fields. Prefilled from the filename (or the existing store file),
  // then from what the store reports after the upload.
  let family = $state(initial ? parseWasmFilename(initial.path).family : '');
  let version = $state(initial ? parseWasmFilename(initial.path).version : '');
  let path = $state(initial?.path ?? '');
  let onChainSha = $state(initial?.sha256 ?? '');
  let onChainSize = $state(initial?.size ?? 0);
  let kind = $state<'backend' | 'frontend'>('backend');
  let wasmType = $state('');
  /** "" follows the wasm type. "true"/"false" overrides it for this catalog row. */
  let memoryKeep = $state('');

  const key = $derived(version ? `${family}@${version}` : family);
  const busy = $derived(phase === 'hashing' || phase === 'uploading' || phase === 'verifying');
  const canUpload = $derived(phase === 'ready' && !!bytes && !!family.trim());
  const canAuthorize = $derived(phase === 'authorize' && !!family.trim() && !!path && !!onChainSha);
  const shaMismatch = $derived(!!localSha && !!onChainSha && localSha !== onChainSha);
  // Pinning a catalog row needs `wasm.authorize`; an uploader holding only
  // `wasm.upload` stops after the verified upload and hands over.
  const canAuthorizeWasm = canDo('wasm.authorize');
  const mayAuthorize = $derived($canAuthorizeWasm !== false);

  function say(line: string) {
    log = [...log, line];
  }

  // ── steps: what the window is doing, for how long ──────────────────────
  let times = $state<StepTimes>({});
  let failedStep = $state('');
  let failedWhy = $state('');
  let now = $state(Date.now());
  let unpackedFrom = $state(0);
  let grantUntil = $state('');
  let sendStarted = $state(0);

  function begin(id: string) {
    times = { ...times, [id]: { start: Date.now() } };
  }
  function finish(id: string) {
    if (times[id] && times[id].end === undefined) times = { ...times, [id]: { ...times[id], end: Date.now() } };
  }
  function fail(id: string, why: string) {
    finish(id);
    failedStep = id;
    failedWhy = why;
  }
  /** The step running now, if any. */
  const activeStep = $derived(Object.keys(times).find((id) => stepState(times, failedStep, id) === 'active') ?? '');
  const activeSecs = $derived(activeStep ? (stepSeconds(times, now, activeStep) ?? 0) : 0);

  const tick = setInterval(() => {
    if (busy) now = Date.now();
  }, 1000);
  onDestroy(() => clearInterval(tick));

  // Closing the tab mid-upload stops it: the browser is the one sending.
  function holdTab(e: BeforeUnloadEvent) {
    if (busy && phase !== 'hashing') e.preventDefault();
  }

  const short = (sha: string) => `${sha.slice(0, 12)}…`;
  const left = $derived(phase === 'uploading' && sendStarted ? secondsLeft(progress.sent, progress.total, now - sendStarted) : null);
  const sent = $derived(progress.total > 0 && progress.chunksDone === progress.chunks);

  const rows = $derived.by((): StepRow[] => {
    const row = (id: string, label: string, detail: string, extra: Partial<StepRow> = {}): StepRow => {
      const state = stepState(times, failedStep, id);
      return { id, label, detail: state === 'failed' ? failedWhy : detail, state, seconds: stepSeconds(times, now, id), ...extra };
    };
    const size = bytes ? formatBytes(bytes.length) : '';
    return [
      row('hash', 'Check the file in your browser',
        localSha
          ? `${size}${unpackedFrom ? ` (unpacked from ${formatBytes(unpackedFrom)})` : ''}, sha256 ${short(localSha)}`
          : 'Reads it and computes its sha256, the fingerprint the store must match.'),
      row('access', 'Get write access to the store',
        grantUntil ? `Granted until ${grantUntil}. Casals takes it back when the upload ends.` : 'Casals lets you write to the casals-store canister for up to an hour.'),
      row('send', progress.chunks ? `Send the file in ${progress.chunks} piece${progress.chunks === 1 ? '' : 's'}` : 'Send the file',
        times.send
          ? `${progress.chunksDone} of ${progress.chunks} sent, ${formatBytes(progress.sent)} of ${formatBytes(progress.total)}${left !== null ? `, about ${duration(left)} left` : ''}`
          : 'Straight from this browser to the store, 1 MB at a time.',
        { progress: progress.total ? Math.round((progress.sent / progress.total) * 100) : 0 }),
      row('check', 'The store checks the file',
        localSha
          ? `It computes the sha256 of what it received and keeps the file only if that is ${short(localSha)}`
          : 'It computes the sha256 of what it received and keeps the file only if it matches.'),
      row('readback', 'Close the upload and read back the saved file',
        onChainSha
          ? `The store holds ${formatBytes(onChainSize)} with sha256 ${short(onChainSha)}: ${shaMismatch ? 'not what this browser sent.' : 'the same file.'}`
          : 'Casals takes back the write access and asks the store for the sha256 it kept.'),
      row('pin', `Pin ${key || 'it'} so canisters may run it`,
        stepState(times, failedStep, 'pin') === 'done'
          ? 'In the catalog. Nothing runs it until someone deploys it.'
          : phase === 'authorize' && !mayAuthorize
            ? 'Needs the wasm.authorize permission. Someone who holds it pins it later.'
            : phase === 'authorize'
              ? 'Your turn: check Kind and WASM type below, then Authorize. Nothing is deployed by this.'
              : 'Records it in the catalog with this sha256. Nothing is deployed by this.'),
    ];
  });

  onMount(() => {
    if (file) void ingest(file);
    window.addEventListener('beforeunload', holdTab);
    return () => window.removeEventListener('beforeunload', holdTab);
  });

  async function ingest(f: File) {
    error = '';
    const parsed = parseWasmFilename(f.name);
    family = parsed.family;
    version = parsed.version;
    path = wasmStorePath(parsed.family, parsed.version);
    if (!wasmType) wasmType = inferWasmType(parsed.family) ?? '';
    phase = 'hashing';
    begin('hash');
    try {
      const buf = await readWasmBytes(f);
      if (!isWasmModule(buf)) {
        throw new Error(`${f.name} is not a WebAssembly module (no \\0asm header) — pick a .wasm or .wasm.gz build`);
      }
      bytes = buf;
      unpackedFrom = buf.length !== f.size ? f.size : 0;
      localSha = await sha256Hex(buf);
      say(`${f.name}: ${formatBytes(buf.length)}${buf.length !== f.size ? ` (gunzipped from ${formatBytes(f.size)})` : ''}, sha256 ${localSha.slice(0, 12)}…`);
      finish('hash');
      phase = 'ready';
    } catch (e: any) {
      error = e?.message ?? String(e);
      fail('hash', error);
      phase = 'pick';
    }
  }

  async function upload() {
    if (!bytes) return;
    const id = get(identity);
    if (!id) {
      error = 'Not authenticated';
      return;
    }
    error = '';
    path = wasmStorePath(family, version);
    const storePath = path;
    const target = storeKey(WASM_NAMESPACE, storePath);
    phase = 'uploading';
    // A retry starts over from the store access; the browser's check still holds.
    times = { hash: times.hash };
    failedStep = '';
    progress = { sent: 0, total: 0, chunks: 0, chunksDone: 0 };
    let ticket;
    let step = 'access';
    try {
      begin('access');
      ticket = await wasmUploadBegin();
      grantUntil = new Date(ticket.expires_at * 1000).toLocaleTimeString();
      say(`store ${ticket.store_id}: Commit granted until ${grantUntil}`);
      finish('access');
      step = 'send';
      begin('send');
      sendStarted = Date.now();
      await uploadToStore({
        identity: id,
        storeCanisterId: ticket.store_id,
        key: target,
        bytes,
        sha256Hex: localSha,
        onProgress: (p) => {
          progress = p;
          // The last piece is in: the store now assembles and hashes the file (commit_batch).
          if (p.chunks && p.chunksDone === p.chunks && step === 'send') {
            finish('send');
            step = 'check';
            begin('check');
          }
        },
      });
      finish('check');
      say(`uploaded ${progress.chunks} chunk(s) to ${target}; the store's sha256 matched`);
      step = 'readback';
      phase = 'verifying';
      begin('readback');
      const got = (await wasmUploadEndFile(target)).files[target];
      onChainSha = got?.sha256 ?? '';
      onChainSize = got?.size ?? bytes.length;
      say(`store reports ${formatBytes(onChainSize)}, sha256 ${onChainSha.slice(0, 12)}…`);
      if (onChainSha !== localSha) {
        error = `sha256 mismatch: browser ${localSha.slice(0, 12)}… vs store ${onChainSha.slice(0, 12)}…`;
        fail('readback', error);
      } else {
        finish('readback');
      }
      phase = 'authorize';
    } catch (e: any) {
      error = e?.message ?? String(e);
      fail(step, step === 'check' && /sha256 mismatch/i.test(error) ? 'The store refused it: what it received has another sha256. Nothing was saved.' : error);
      // Never leave a Commit grant behind on a failed upload.
      if (ticket) await wasmUploadEndFile(target).catch(() => {});
      phase = 'ready';
    }
  }

  async function authorize() {
    error = '';
    failedStep = '';
    begin('pin');
    try {
      await wasmAuthorize({
        key,
        path: path.startsWith('/') ? path : storeKey(WASM_NAMESPACE, path),
        sha256: onChainSha,
        kind,
        type: wasmType,
        memory_keep: memoryKeep === 'true' || (!memoryKeep && upgradeMemoryKeepForWasm({ key, wasm_type: wasmType })) ? 'true' : '',
      });
      say(`authorized ${key}`);
      finish('pin');
      phase = 'done';
      ondone?.();
    } catch (e: any) {
      error = e?.message ?? String(e);
      fail('pin', error);
    }
  }

  function cancel() {
    if (busy) return;
    oncancel?.();
  }
</script>

<div class="fixed inset-0 z-40 flex items-center justify-center" transition:fade={{ duration: 150 }}>
  <button type="button" class="absolute inset-0 bg-primary-900/40 backdrop-blur-sm" aria-label="Close" onclick={cancel}></button>
  <div
    class="relative bg-white rounded-xl shadow-xl max-w-lg w-full mx-4 p-6 max-h-[90vh] overflow-y-auto"
    transition:scale={{ start: 0.95, duration: 200 }}
  >
    <h3 class="text-lg font-semibold text-primary-900 mb-1">
      {existing ? 'Authorize store file' : 'Upload WASM'}
    </h3>
    <p class="text-sm text-primary-500 mb-4">
      {#if existing}
        Pin a file already in the <span class="font-mono">casals-store</span> store so canisters may run it.
      {:else}
        Your browser sends this file to the <span class="font-mono">casals-store</span> canister, which keeps it only if it
        received exactly the same bytes. Pinning it then lets canisters run it.
      {/if}
    </p>

    {#if error}
      <div class="mb-4 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div>
    {/if}

    <div class="space-y-4">
      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="label" for="upload-family">Family <span class="text-red-500">*</span></label>
          <input id="upload-family" class="input font-mono" bind:value={family} disabled={busy || phase === 'done'} placeholder="hello-world-basilisk" />
        </div>
        <div>
          <label class="label" for="upload-version">Version</label>
          <input id="upload-version" class="input font-mono" bind:value={version} disabled={busy || phase === 'done'} placeholder="1.0.0" />
        </div>
      </div>

      <div>
        <label class="label" for="upload-path">Store path</label>
        <input id="upload-path" class="input font-mono text-xs" value={storeKey(WASM_NAMESPACE, path || wasmStorePath(family || '…', version))} readonly />
      </div>

      {#if !existing}
        <div class="rounded-lg border border-[var(--color-border-primary)] px-4 py-3">
          <StepList {rows} />
          {#if busy && phase !== 'hashing'}
            <p class="mt-3 border-t border-primary-100 pt-2 text-xs text-primary-500" data-testid="keep-open">
              {#if activeStep !== 'send' && activeSecs >= SLOW_AFTER_SECS}
                Still waiting for the Internet Computer. A call can take a minute when the network is busy; nothing is lost
                while you wait. Keep this window open: your browser is the one sending the file.
              {:else}
                Keep this window open until the upload ends: your browser is the one sending the file.
              {/if}
            </p>
          {/if}
        </div>
      {/if}

      {#if onChainSha}
        <div class="rounded-lg border px-3 py-2 text-xs {shaMismatch ? 'border-red-200 bg-red-50 text-red-700' : 'border-emerald-200 bg-emerald-50 text-emerald-800'}">
          <div class="flex justify-between gap-3">
            <span>sha256 the store kept</span>
            <span>{formatBytes(onChainSize)}</span>
          </div>
          <div class="font-mono break-all mt-0.5">{onChainSha}</div>
          {#if localSha && !shaMismatch}
            <div class="mt-0.5">matches the file hashed in this browser</div>
          {/if}
        </div>
      {/if}

      {#if phase === 'authorize' && !mayAuthorize}
        <div class="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
          {#if existing}
            Authorizing a store file takes the <span class="font-mono">wasm.authorize</span> permission (or a controller).
          {:else}
            Uploaded and verified. Pinning it in the catalog takes the <span class="font-mono">wasm.authorize</span> permission
            (or a controller). The list shows the file as <strong>not authorized</strong> until someone with it authorizes it.
          {/if}
        </div>
      {/if}

      {#if (phase === 'authorize' && mayAuthorize) || phase === 'done'}
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="label" for="upload-kind">Kind</label>
            <select id="upload-kind" class="input" bind:value={kind} disabled={phase === 'done'}>
              <option value="backend">Backend</option>
              <option value="frontend">Frontend</option>
            </select>
          </div>
          <div>
            <label class="label" for="upload-type">WASM type</label>
            <select id="upload-type" class="input" bind:value={wasmType} disabled={phase === 'done'}>
              <option value="">(infer from family name)</option>
              <option value="motoko">Motoko</option>
              <option value="rust">Rust</option>
              <option value="basilisk">Basilisk</option>
              <option value="baton">Baton</option>
              <option value="multisig">Multisig</option>
              <option value="assets">Assets (certified)</option>
            </select>
          </div>
        </div>
        <div>
          <label class="label" for="upload-memory-keep">Wasm heap on upgrade</label>
          <select id="upload-memory-keep" class="input" bind:value={memoryKeep} disabled={phase === 'done'}>
            <option value="">Follow the wasm type</option>
            <option value="true">Keep (Motoko enhanced persistence)</option>
            <option value="false">Do not keep (legacy Motoko)</option>
          </select>
          <p class="text-xs text-primary-400 mt-1">
            Current Motoko keeps the heap. Rust, Basilisk, and asset canisters must not. Override only for a Motoko build compiled with <span class="font-mono">--legacy-persistence</span>.
          </p>
        </div>
      {/if}

      {#if log.length}
        <details class="text-xs" open={!!existing}>
          <summary class="cursor-pointer text-primary-500 hover:text-primary-800">Technical log</summary>
          <pre class="mt-1 rounded-lg bg-primary-50 border border-[var(--color-border-primary)] px-3 py-2 text-[11px] leading-relaxed text-primary-600 max-h-32 overflow-y-auto whitespace-pre-wrap">{log.join('\n')}</pre>
        </details>
      {/if}
    </div>

    <div class="flex justify-end gap-2 mt-6">
      <button type="button" class="btn-secondary btn-sm" onclick={cancel} disabled={busy} title={busy ? 'An upload cannot be stopped halfway; it ends on its own' : undefined}>
        {phase === 'done' ? 'Close' : 'Cancel'}
      </button>
      {#if phase === 'pick' || phase === 'hashing' || phase === 'ready' || phase === 'uploading' || phase === 'verifying'}
        <button type="button" class="btn-primary btn-sm" onclick={upload} disabled={!canUpload}>
          {#if phase === 'hashing'}Checking…{:else if phase === 'uploading'}Uploading…{:else if phase === 'verifying'}Reading back…{:else}Upload{/if}
        </button>
      {:else if phase === 'authorize' && mayAuthorize}
        <button type="button" class="btn-primary btn-sm" onclick={authorize} disabled={!canAuthorize}>Authorize {key || ''}</button>
      {:else if phase === 'authorize'}
        <button type="button" class="btn-primary btn-sm" onclick={() => ondone?.()}>Done</button>
      {/if}
    </div>
  </div>
</div>
