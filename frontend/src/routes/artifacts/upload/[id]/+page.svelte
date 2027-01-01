<script lang="ts">
  // One upload, by the id in the address. Live while this tab sends it; otherwise the conductor's record of it,
  // followed while another tab sends, and taken up again here if the page that sent it closed early.
  import { onDestroy } from 'svelte';
  import { page } from '$app/stores';
  import { orchestraGet, uploadGet, type UploadRecord } from '$lib/api';
  import { principal } from '$lib/auth';
  import { copyText } from '$lib/clipboard';
  import { pageTitle } from '$lib/stores/pageTitle';
  import UploadPicker from '$lib/components/UploadPicker.svelte';
  import UploadRow from '$lib/components/UploadRow.svelte';
  import { currentUpload, startUpload } from '$lib/uploadJob.svelte';
  import { readFile, readFolder } from '$lib/uploadPick';
  import { compare, matchRecord, type Picked } from '$lib/uploadPlan';
  import { liveRow, recordRow } from '$lib/uploadRows';
  import { duration } from '$lib/uploadSteps';
  import { listStore } from '$lib/wasmStoreClient';
  import { formatBytes } from '$lib/wasmStorePath';

  const POLL_MS = 3000;
  /** A record not ended whose page said nothing for this long: that page has closed. */
  const QUIET_SECS = 120;

  const id = $derived(Number($page.params.id));
  const job = $derived(currentUpload()?.id === id ? currentUpload() : null);

  let record = $state.raw<UploadRecord | null>(null);
  let error = $state('');
  let linkCopied = $state(false);
  let timer: ReturnType<typeof setTimeout> | undefined;
  let gone = false;

  // The record lists every artifact; the ones this tab sends show live. A taken-up upload sends only some of them.
  const rows = $derived.by(() => {
    if (!record) return job ? job.rows.map((r) => liveRow(r, job.now)) : [];
    return record.items.map((it, i) => {
      const r = job?.rows.find((x) => x.index === i);
      return r && job ? liveRow(r, job.now) : recordRow(it, i);
    });
  });
  const live = $derived(!!job && job.phase !== 'done');
  const quiet = $derived(!!record && !record.ended && record.now - record.seen > QUIET_SECS);
  const unsent = $derived(record ? record.items.filter((it) => !['done', 'skipped'].includes(it.state)).length : 0);
  const mine = $derived(!!record && record.caller === $principal);
  const canResume = $derived(!job && mine && unsent > 0 && (!!record?.ended || quiet));

  const status = $derived.by(() => {
    if (live) return { text: 'Uploading', style: 'bg-blue-50 text-blue-700 border-blue-200' };
    const items = job ? job.rows.map((r) => r.state) : (record?.items ?? []).map((it) => it.state);
    if (!items.length) return null;
    if (!job && record && !record.ended && !quiet) return { text: 'Uploading elsewhere', style: 'bg-blue-50 text-blue-700 border-blue-200' };
    if (items.includes('failed')) return { text: 'Done, with failures', style: 'bg-red-50 text-red-700 border-red-200' };
    if (items.some((s) => s === 'stopped' || s === 'waiting' || s === 'sending')) return { text: 'Stopped', style: 'bg-amber-50 text-amber-800 border-amber-200' };
    return { text: 'Done', style: 'bg-emerald-50 text-emerald-700 border-emerald-200' };
  });

  $effect(() => pageTitle.set(status ? `${status.text}: upload ${id}` : `Upload ${id}`));

  async function load() {
    if (gone) return;
    try {
      record = await uploadGet(id);
      error = '';
    } catch (e: any) {
      error = e?.message ?? String(e);
    }
    clearTimeout(timer);
    if (!gone && record && !record.ended && !job && !quiet) timer = setTimeout(load, POLL_MS);
  }

  $effect(() => {
    // Again when the live job ends: the record then holds what the conductor read back.
    void id;
    void (job?.phase === 'done');
    void load();
  });
  onDestroy(() => {
    gone = true;
    clearTimeout(timer);
  });

  async function copyLink() {
    await copyText(location.href);
    linkCopied = true;
    setTimeout(() => (linkCopied = false), 1500);
  }

  // ── taking it up again ───────────────────────────────────────────────────
  let again = $state.raw<Picked[]>([]);
  let againErrors = $state<string[]>([]);
  let resumeError = $state('');
  let resuming = $state(false);
  let readingAgain = $state(0);
  const match = $derived(record ? matchRecord(record.items, again) : null);

  async function pickAgain(files: File[], folders: { name: string; files: File[] }[]) {
    readingAgain += files.length + folders.length;
    for (const f of files) {
      try {
        again = [...again, await readFile(f)];
      } catch (e: any) {
        againErrors = [...againErrors, `${f.name}: ${e?.message ?? e}`];
      }
      readingAgain -= 1;
    }
    for (const d of folders) {
      try {
        // A folder carries no namespace of its own: give it the namespace of the bundle it hashes to.
        const p = await readFolder(d.name, d.files);
        const it = record?.items.find((x) => x.kind === 'bundle' && x.sha256 === (p.kind === 'bundle' ? p.hash : ''));
        again = [...again, it && p.kind === 'bundle' ? { ...p, namespace: it.target } : p];
      } catch (e: any) {
        againErrors = [...againErrors, `${d.name}/: ${e?.message ?? e}`];
      }
      readingAgain -= 1;
    }
  }

  async function resume() {
    if (!record || !match) return;
    resuming = true;
    resumeError = '';
    try {
      const indexes = Object.keys(match.found).map(Number);
      const picked = indexes.map((i) => match.found[i]);
      const store = await listStore((await orchestraGet()).store_id);
      await startUpload(picked, picked.map((p) => compare(p, store)), { pin: true, resume: { id, indexes } });
      again = [];
    } catch (e: any) {
      resumeError = e?.message ?? String(e);
    } finally {
      resuming = false;
    }
  }
</script>

<div class="mx-auto max-w-4xl space-y-5">
  <a href="/artifacts" class="text-xs text-primary-500 hover:text-primary-800">← Artifacts</a>

  {#if error && !record && !job}
    <div class="card space-y-2 p-6 text-sm text-primary-600" role="alert">
      <p class="font-semibold text-primary-900">This upload can't be shown</p>
      <p>{error}</p>
    </div>
  {:else if !record && !job}
    <div class="card space-y-3 p-6"><div class="skeleton h-6 w-1/2"></div><div class="skeleton h-24 w-full"></div></div>
  {:else}
    <header class="!mt-2 flex flex-wrap items-start justify-between gap-3">
      <div class="min-w-0">
        <div class="flex flex-wrap items-center gap-2.5">
          <h1 class="text-xl font-semibold text-primary-900">Upload {id}</h1>
          {#if status}
            <span class="badge border {status.style}" data-testid="status">
              {#if live}<span class="h-1.5 w-1.5 animate-pulse rounded-full bg-current"></span>{/if}{status.text}
            </span>
          {/if}
        </div>
        {#if record}
          <p class="mt-1 text-xs text-primary-500" title={record.caller}>
            {rows.length} artifact{rows.length === 1 ? '' : 's'} · started by {mine ? 'you' : `${record.caller.slice(0, 5)}…${record.caller.slice(-3)}`},
            {new Date(record.started * 1000).toLocaleString()}
          </p>
        {/if}
      </div>
      <button type="button" class="btn-secondary btn-sm" onclick={copyLink}>{linkCopied ? 'Link copied' : 'Copy link'}</button>
    </header>

    {#if job}
      {@const total = job.bytesTotal}
      {@const pct = job.piecesTotal ? Math.round((job.piecesSent / job.piecesTotal) * 100) : Math.round((job.finishedCount / Math.max(1, job.rows.length)) * 100)}
      {@const left = job.secondsLeft}
      <section class="card space-y-3 p-5 sm:p-6" data-testid="total">
        <div class="flex flex-wrap items-baseline justify-between gap-2">
          <p class="text-sm font-medium text-primary-900">
            {#if live}
              {job.finishedCount} of {job.rows.length} done · {formatBytes(job.bytesSent)} of {formatBytes(total)} sent
            {:else}
              Done in {duration(Math.round((job.ended - job.started) / 1000))}: {job.rows.length - job.failedCount} of {job.rows.length} in the store{job.failedCount ? `, ${job.failedCount} failed` : ''}
            {/if}
          </p>
          {#if live}
            <p class="text-sm tabular-nums text-primary-600" data-testid="eta">
              {left === null ? 'Working out the time left…' : left === 0 ? 'Finishing…' : `About ${duration(left)} left`}
            </p>
          {/if}
        </div>
        <div class="h-2.5 w-full overflow-hidden rounded bg-primary-100">
          <div class="h-2.5 transition-all {job.failedCount ? 'bg-amber-500' : live ? 'bg-blue-600' : 'bg-emerald-600'}" style:width={`${live ? pct : 100}%`}></div>
        </div>
        {#if live}
          <p class="text-xs text-primary-500">
            Keep this tab open: your browser is the one sending. You can use the rest of Casals meanwhile; the header shows how far
            it is. Write access to the store lasts until {new Date(job.grantUntil * 1000).toLocaleTimeString()} and is taken back when
            the upload ends.
          </p>
        {:else}
          <p class="text-xs text-primary-500">
            Nothing is deployed yet. <a class="underline hover:text-primary-800" href="/artifacts">See them in Artifacts</a>, deploy a WASM from
            <a class="underline hover:text-primary-800" href="/orchestra">Orchestra</a>, or <a class="underline hover:text-primary-800" href="/artifacts/upload/new">upload more</a>.
          </p>
          {#if record?.items.some((it) => it.kind === 'bundle' && it.state === 'done')}
            <p class="text-xs text-primary-500">
              A stand template that ships one of these bundles keeps the hash it pins: new stands refuse the new upload until the
              template carries its hash. <span class="font-mono">casals upgrade --content &lt;namespace&gt;</span> writes it; so does
              <span class="font-mono">section_set</span> with the template's <span class="font-mono">content_sha256</span>.
            </p>
          {/if}
        {/if}
        {#if job.error}<p class="text-xs text-red-700">{job.error}</p>{/if}
      </section>
    {:else if record && !record.ended && !quiet}
      <section class="card p-5 text-sm text-primary-600">
        Another tab or computer is sending this upload. This page follows it.
      </section>
    {/if}

    {#if canResume}
      <section class="card space-y-3 p-5 sm:p-6" data-testid="resume">
        <p class="text-sm text-primary-800">
          <strong>{unsent} artifact{unsent === 1 ? ' was' : 's were'} not sent:</strong> the page sending them closed first. Pick the same
          files again to send them; anything already in the store is not sent twice.
        </p>
        <UploadPicker onpick={pickAgain} disabled={resuming} hint="The same files as before: they are matched by name and sha256" />
        {#each againErrors as e, i (i)}<p class="text-xs text-red-700">{e}</p>{/each}
        {#if readingAgain}<p class="text-xs text-primary-500">Reading and hashing {readingAgain} file{readingAgain === 1 ? '' : 's'}…</p>{/if}
        {#if match && again.length}
          <p class="text-xs text-primary-600">
            {Object.keys(match.found).length} of {unsent} found{match.missing.length ? `; still missing: ${match.missing.map((i) => record!.items[i].name).join(', ')}` : ''}.
            {#if match.sent.length}Already sent, so not again: {match.sent.map((p) => p.fileName).join(', ')}.{/if}
            {#if match.extra.length}Not part of this upload, or not the same bytes: {match.extra.map((p) => p.fileName).join(', ')}.{/if}
          </p>
          <button type="button" class="btn-primary btn-sm" onclick={resume} disabled={resuming || !!readingAgain || !Object.keys(match.found).length}>
            {resuming ? 'Starting…' : `Send ${Object.keys(match.found).length}`}
          </button>
        {/if}
        {#if resumeError}<p class="text-xs text-red-700">{resumeError}</p>{/if}
      </section>
    {/if}

    <section class="card p-0">
      <ol data-testid="upload-rows">
        {#each rows as row (row.key)}
          <UploadRow {row} />
        {/each}
      </ol>
    </section>
  {/if}
</div>
