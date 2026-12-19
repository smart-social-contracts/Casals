<script lang="ts">
  import { readDrop } from '$lib/uploadPick';

  // Where files and folders come in: dropped, or picked with the two buttons.
  interface Props {
    onpick: (files: File[], folders: { name: string; files: File[] }[]) => void;
    disabled?: boolean;
    hint?: string;
  }
  let { onpick, disabled = false, hint = 'WASMs (.wasm, .wasm.gz), packed bundles (.tgz, .tar.gz), or a frontend\'s built folder' }: Props = $props();

  let over = $state(false);
  let fileInput = $state<HTMLInputElement>();
  let folderInput = $state<HTMLInputElement>();

  async function drop(e: DragEvent) {
    e.preventDefault();
    over = false;
    if (disabled || !e.dataTransfer) return;
    const { files, folders } = await readDrop(e.dataTransfer);
    onpick(files, folders);
  }

  function pickedFolder(list: FileList | null) {
    const files = Array.from(list ?? []);
    if (!files.length) return;
    const name = (files[0].webkitRelativePath || files[0].name).split('/')[0];
    onpick([], [{ name, files }]);
  }
</script>

<div
  role="region"
  aria-label="Drop files here"
  class="rounded-xl border-2 border-dashed px-6 py-8 text-center transition-colors {over ? 'border-blue-500 bg-blue-50' : 'border-primary-200 bg-white'}"
  ondragover={(e) => {
    e.preventDefault();
    over = !disabled;
  }}
  ondragleave={() => (over = false)}
  ondrop={drop}
>
  <p class="text-sm font-medium text-primary-900">Drop files or folders here</p>
  <p class="mt-1 text-xs text-primary-500">{hint}</p>
  <div class="mt-4 flex flex-wrap justify-center gap-2">
    <button type="button" class="btn-secondary btn-sm" onclick={() => fileInput?.click()} {disabled}>Add files</button>
    <button type="button" class="btn-secondary btn-sm" onclick={() => folderInput?.click()} {disabled}>Add a folder</button>
  </div>
  <input
    bind:this={fileInput}
    type="file"
    class="hidden"
    data-testid="pick-files"
    multiple
    accept=".wasm,.gz,.tgz,.tar"
    onchange={(e) => {
      onpick(Array.from(e.currentTarget.files ?? []), []);
      e.currentTarget.value = '';
    }}
  />
  <input
    bind:this={folderInput}
    type="file"
    class="hidden"
    data-testid="pick-folder"
    webkitdirectory
    multiple
    onchange={(e) => {
      pickedFolder(e.currentTarget.files);
      e.currentTarget.value = '';
    }}
  />
</div>
