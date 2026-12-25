import type { CanisterKind, OrchestraView, Wasm } from '$lib/api';
import { resolveWasmType, wasmTypeTags } from './canisterTypes.ts';
import { verCmp } from './artifacts.ts';
import { isPrincipalText } from './candidText.ts';

/** `canister_create` arguments. */
export interface CreateCanisterPayload {
  stand: string;
  name: string;
  wasm: string;
  install_arg?: string;
  config?: { method: string; arg: string }[];
}

export const familyOf = (key: string): string => (key || '').split('@')[0];
export const versionOf = (key: string): string => (key || '').split('@').slice(1).join('@');

/** Catalog rows of a family, newest first. */
export function membersInFamily(family: string, catalog: Wasm[]): Wasm[] {
  return catalog.filter((w) => familyOf(w.key) === family).sort((a, b) => verCmp(versionOf(b.key), versionOf(a.key)));
}

/** A pinned `family@version`, or the newest row of a bare family. */
export function catalogEntryForKey(key: string, catalog: Wasm[]): Wasm | undefined {
  return key.includes('@') ? catalog.find((w) => w.key === key) : membersInFamily(key, catalog)[0];
}

/** Version options for a family, newest first: the first one is the default. Every value is a whole catalog key,
 *  the only thing the conductor looks a WASM up by. */
export function versionOptions(family: string, catalog: Wasm[]): { value: string; label: string }[] {
  return membersInFamily(family, catalog).map((m, i) => ({
    value: m.key,
    label: `${versionOf(m.key) ? `v${versionOf(m.key)}` : m.key}${i === 0 ? ' · latest' : ''}`,
  }));
}

export function wasmTypeForWasmKey(key: string, catalog: Wasm[]): string {
  const entry = catalogEntryForKey(key, catalog);
  return resolveWasmType(entry ?? { key: familyOf(key) });
}

export function kindForWasmKey(key: string, catalog: Wasm[]): CanisterKind {
  return catalogEntryForKey(key, catalog)?.kind === 'frontend' ? 'frontend' : 'backend';
}

export function wasmFamilyLabel(family: string, catalog: Wasm[]): string {
  const tags = wasmTypeTags(wasmTypeForWasmKey(family, catalog));
  return `${family} (${kindForWasmKey(family, catalog)}${tags.length ? ` · ${tags.join(', ')}` : ''})`;
}

export function parseSignerLines(text: string): string[] {
  return text.split(/[\n,]+/).map((s) => s.trim()).filter(Boolean);
}

/** Principals that are never a top commander: anyone at all, and the IC's management canister. */
const ANONYMOUS_PRINCIPAL = '2vxsx-fae';
const MANAGEMENT_CANISTER = 'aaaaa-aa';

export interface TopCommanderOption {
  /** the principal the new baton names: a canister id, never a name to be looked up later */
  value: string;
  label: string;
  /** offered as the default: only the orchestra's governance committee */
  preselect: boolean;
}

/**
 * Committee canisters a new baton in `stand` can name as its top commander: the orchestra's governance committee
 * (orchestra.multisig_id) first, the only one offered as the default, then committees of that same stand, each by
 * its full id. A committee of another stand is not offered.
 */
export function multisigCommanderOptions(view: OrchestraView | null, stand: string): TopCommanderOption[] {
  const o = view?.orchestra;
  if (!o) return [];
  const governance = (o.multisig_id ?? '').trim();
  const out: TopCommanderOption[] = [];
  const gov = governance ? o.canisters.find((c) => c.canister_id === governance) : undefined;
  if (governance) {
    out.push({ value: governance, label: `${gov?.name ?? 'governance committee'} — the orchestra's governance committee (${governance})`, preselect: true });
  }
  for (const c of o.canisters) {
    if (c.stand !== stand || !c.canister_id || c.canister_id === governance || resolveWasmType(c) !== 'multisig') continue;
    out.push({ value: c.canister_id, label: `${c.name} — committee of stand ${c.stand} (${c.canister_id})`, preselect: false });
  }
  return out;
}

export function buildCreateCanisterPayload(
  stand: string,
  values: {
    name: string;
    wasm_key: string;
    signers_text?: string;
    threshold?: string;
    expiry_days?: string;
    top_commander?: string;
    top_commander_custom?: string;
  },
  catalog: Wasm[],
): CreateCanisterPayload {
  const wasm = catalogEntryForKey(values.wasm_key.trim(), catalog)?.key ?? values.wasm_key.trim();
  const type = wasmTypeForWasmKey(wasm, catalog);
  const payload: CreateCanisterPayload = { stand, name: values.name.trim(), wasm };
  if (type === 'multisig') {
    const signers = parseSignerLines(values.signers_text ?? '');
    if (!signers.length) throw new Error('Add at least one signer principal for the multisig');
    const threshold = Math.max(1, parseInt(values.threshold ?? '1', 10) || 1);
    if (threshold > signers.length) throw new Error(`Threshold (${threshold}) cannot exceed signer count (${signers.length})`);
    const expiry = Math.max(1, parseInt(values.expiry_days ?? '7', 10) || 7) * 86400;
    const vec = signers.map((s) => `principal "${s}"`).join('; ');
    payload.config = [{ method: 'configure', arg: `(vec { ${vec} } : vec principal, ${threshold} : nat, ${expiry} : nat)` }];
  }
  const top = (values.top_commander === '__custom__' ? values.top_commander_custom : values.top_commander)?.trim();
  if (type === 'baton' && top) {
    if (!isPrincipalText(top)) throw new Error(`The top commander must be a principal (a canister id or a user's principal), not ${JSON.stringify(top)}`);
    if (top === ANONYMOUS_PRINCIPAL) throw new Error('The top commander cannot be the anonymous principal: anybody could then command the baton.');
    if (top === MANAGEMENT_CANISTER) throw new Error('The top commander cannot be the management canister (aaaaa-aa): it is no one who could command the baton.');
    payload.install_arg = `(record { top_commander = principal "${top}" })`;
  }
  return payload;
}
