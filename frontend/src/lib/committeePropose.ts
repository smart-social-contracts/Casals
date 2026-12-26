/**
 * What a committee's `propose` refuses, said before the proposal is sent, in the committee's own sentences
 * (packages/orchestration/multisig/src/main.mo: actionRefusal, the open proposals of one signer, the size of a
 * proposal). The committee checks each again; this only says it first. Pure: node:test imports it directly.
 */

import { principalOf } from './approvalView.ts';

export const OPEN_PROPOSALS_PER_SIGNER = 20;
export const PROPOSAL_MAX_BYTES = 1_900_000;
const ANONYMOUS = '2vxsx-fae';

function idText(v: unknown): string {
  return principalOf(v) || (typeof v === 'string' ? v.trim() : '');
}

function size(v: unknown): number {
  if (v instanceof Uint8Array) return v.length;
  if (Array.isArray(v) && v.every((n) => typeof n === 'number')) return v.length;
  if (typeof v === 'string') return new TextEncoder().encode(v).length;
  return 0;
}

/** About the bytes a proposal of `action` takes (as the committee counts it: blobs and texts, and a margin). */
export function proposalBytes(action: Record<string, unknown>): number {
  const kind = Object.keys(action)[0] ?? '';
  const a = (action[kind] ?? {}) as Record<string, unknown>;
  const list = (v: unknown) => (Array.isArray(v) ? v.length : 0);
  let n = 0;
  switch (kind) {
    case 'UpgradeBaton': n = size(a.wasm_module) + size(a.arg); break;
    case 'UpgradeCanister': n = size(a.key) + size(a.arg) + size(a.sha256); break;
    case 'SetPolicy': n = size(a.policy_json); break;
    case 'CallCanister': n = size(a.method) + size(a.arg_json); break;
    case 'AddCommander': n = (Array.isArray(a.capabilities) ? a.capabilities : []).reduce((t: number, c) => t + size(c) + 8, 0); break;
    case 'SetCanisterControllers': n = 32 * list(a.controllers); break;
    case 'UpdateBatonSettings': n = 32 * (list(a.add_controllers) + list(a.remove_controllers)); break;
    case 'ManageSigners': n = 32 * (list(a.add) + list(a.remove)); break;
    case 'DestroyStand': n = size(a.stand); break;
    case 'DestroyCanisters': n = 32 * list(a.canister_ids); break;
    default: n = 0;
  }
  return 256 + n + 32; // the proposer's own approval
}

function validCapability(c: unknown): boolean {
  return typeof c === 'string' && /^[a-z0-9_:.-]{1,64}$/.test(c);
}

/**
 * What the proposer types before sending an action that destroys canisters or changes who controls a canister or who
 * signs for the committee: the stand's or canister's name (its id when Casals knows no name), `destroy N` for a batch,
 * `change signers` for the signers. Null for the other actions. `nameOf` gives Casals' name for a canister id, or ''.
 */
export function confirmationFor(action: Record<string, unknown>, nameOf: (id: string) => string = () => ''): string | null {
  const kind = Object.keys(action)[0] ?? '';
  const a = (action[kind] ?? {}) as Record<string, unknown>;
  const named = (v: unknown) => {
    const id = idText(v);
    return nameOf(id).trim() || id;
  };
  switch (kind) {
    case 'DestroyStand': return typeof a.stand === 'string' && a.stand.trim() ? a.stand.trim() : null;
    case 'DestroyCanister': return named(a.canister_id) || null;
    case 'DestroyCanisters': return `destroy ${Array.isArray(a.canister_ids) ? a.canister_ids.length : 0}`;
    case 'SetCanisterControllers': return named(a.canister_id) || null;
    case 'UpdateBatonSettings': return named(a.baton_id) || null;
    case 'ManageSigners': return 'change signers';
    default: return null;
  }
}

/** Whether what was typed confirms: the text itself, spaces at either end aside. */
export function confirms(typed: string, expected: string | null): boolean {
  return expected === null || typed.trim() === expected;
}

/**
 * When the action runs once it is sent. The committee records the proposer's approval with the proposal and runs it
 * as soon as the approvals reach the threshold (main.mo: propose, runIfApproved): at a threshold of 1, sending runs it.
 * `threshold` is null when it could not be read.
 */
export function whenItRuns(threshold: number | null): string {
  if (threshold === null || !Number.isFinite(threshold)) {
    return 'The committee\'s threshold could not be read: if it needs one approval, sending runs this at once.';
  }
  if (threshold <= 1) return 'This committee needs one approval, and yours comes with the proposal: sending runs this at once.';
  const more = threshold - 1;
  return `This committee needs ${threshold} approvals. Yours comes with the proposal; it runs when ${more} more ${more === 1 ? 'signer approves' : 'signers approve'}.`;
}

/** The committee's refusal of proposing `action`, or null. `openByMe`: the caller's pending, unexpired proposals. */
export function proposeRefusal(action: Record<string, unknown>, ctx: { openByMe?: number } = {}): string | null {
  const kind = Object.keys(action)[0] ?? '';
  const a = (action[kind] ?? {}) as Record<string, unknown>;
  const ids = (v: unknown) => (Array.isArray(v) ? v.map(idText) : []);
  if (kind === 'SetCanisterControllers') {
    const list = ids(a.controllers);
    if (!list.length) {
      return 'refusing to leave the canister without a controller; to make it immutable on purpose, give it a blackhole canister as its only controller';
    }
    if (list.includes(ANONYMOUS)) return 'the anonymous principal cannot be a controller';
  }
  if (kind === 'UpdateBatonSettings' && ids(a.add_controllers).includes(ANONYMOUS)) return 'the anonymous principal cannot be a controller';
  if (kind === 'AddCommander') {
    const caps = Array.isArray(a.capabilities) ? a.capabilities : [];
    if (!caps.length) return 'a commander needs at least one capability';
    const bad = caps.find((c) => !validCapability(c));
    if (bad !== undefined) return `not a Baton capability: ${String(bad).slice(0, 64)}`;
  }
  if (kind === 'ApplySheet') return 'ApplySheet is no longer supported: the conductor has no apply method; file the change as its own action';
  if ((ctx.openByMe ?? 0) >= OPEN_PROPOSALS_PER_SIGNER) {
    return `a signer may have at most ${OPEN_PROPOSALS_PER_SIGNER} open proposals; let some be decided, rejected or expire first`;
  }
  if (proposalBytes(action) > PROPOSAL_MAX_BYTES) {
    return `a proposal takes at most about ${PROPOSAL_MAX_BYTES} bytes; for a larger module use UpgradeCanister, which streams it from the store by its key`;
  }
  return null;
}
