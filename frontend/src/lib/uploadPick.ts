// Files a person picks or drops, read into the artifacts an upload page sends: a WASM per .wasm / .wasm.gz, a bundle
// per .tgz / .tar.gz and per folder. Everything is hashed here, in the browser, before anything is sent.

import { filesFromDirectory, filesFromTarball, isTarball } from './bundle';
import { inferWasmType } from './canisterTypes';
import { withProperties, type Picked, type PickedBundle } from './uploadPlan';
import { bundleNamespace, isWasmModule, parseBundleFilename, parseWasmFilename, readWasmBytes, sha256Hex } from './wasmStorePath';

let seq = 0;
const nextId = () => `p${++seq}`;

/** One picked file: a WASM or a packed bundle, or why it is neither. */
export async function readFile(f: File): Promise<Picked> {
  if (isTarball(f.name)) {
    const { files: read } = await filesFromTarball(new Uint8Array(await f.arrayBuffer()));
    const { files, properties, hash } = await withProperties(read);
    const parsed = parseBundleFilename(f.name);
    const bundle: PickedBundle = {
      kind: 'bundle', id: nextId(), fileName: f.name, files, properties, hash,
      namespace: parsed.family ? bundleNamespace(parsed.family, parsed.version) : '',
    };
    return bundle;
  }
  const bytes = await readWasmBytes(f);
  if (!isWasmModule(bytes)) throw new Error(`${f.name} is neither a WASM (.wasm, .wasm.gz) nor a bundle (.tgz, .tar.gz)`);
  const { family, version } = parseWasmFilename(f.name);
  const wasmType = inferWasmType(family) ?? '';
  return {
    kind: 'wasm', id: nextId(), fileName: f.name, family, version, bytes, packedSize: bytes.length !== f.size ? f.size : 0,
    sha256: await sha256Hex(bytes), pin: true, canisterKind: wasmType === 'assets' ? 'frontend' : 'backend', wasmType, memoryKeep: '',
  };
}

/** A folder: a frontend's built dist/, as one bundle. Its namespace is for the person to give. */
export async function readFolder(name: string, files: File[]): Promise<Picked> {
  const { files: own, properties, hash } = await withProperties(await filesFromDirectory(files));
  return { kind: 'bundle', id: nextId(), fileName: `${name}/`, files: own, properties, hash, namespace: '' };
}

/** What was dropped: loose files, and each dropped folder with its files (their paths kept, as a folder picker gives). */
export async function readDrop(dt: DataTransfer): Promise<{ files: File[]; folders: { name: string; files: File[] }[] }> {
  const entries = Array.from(dt.items ?? [])
    .map((it) => (it.kind === 'file' ? it.webkitGetAsEntry?.() : null))
    .filter((e): e is FileSystemEntry => !!e);
  if (!entries.length) return { files: Array.from(dt.files ?? []), folders: [] };
  const files: File[] = [];
  const folders: { name: string; files: File[] }[] = [];
  for (const entry of entries) {
    if (entry.isDirectory) folders.push({ name: entry.name, files: await walk(entry as FileSystemDirectoryEntry, entry.name) });
    else files.push(await fileOf(entry as FileSystemFileEntry));
  }
  return { files, folders };
}

function fileOf(entry: FileSystemFileEntry): Promise<File> {
  return new Promise((resolve, reject) => entry.file(resolve, reject));
}

async function walk(dir: FileSystemDirectoryEntry, path: string): Promise<File[]> {
  const reader = dir.createReader();
  const out: File[] = [];
  for (;;) {
    // readEntries answers in batches (100 in Chrome) until it gives an empty one.
    const batch = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject));
    if (!batch.length) return out;
    for (const e of batch) {
      if (e.isDirectory) out.push(...(await walk(e as FileSystemDirectoryEntry, `${path}/${e.name}`)));
      else {
        const f = await fileOf(e as FileSystemFileEntry);
        Object.defineProperty(f, 'webkitRelativePath', { value: `${path}/${f.name}` });
        out.push(f);
      }
    }
  }
}
