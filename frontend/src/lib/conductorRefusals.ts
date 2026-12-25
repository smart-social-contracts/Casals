/**
 * What the conductor refuses to do with a canister for a caller who is not one of its controllers, said before the
 * page offers it (src/canisters.py check_acts / check_deployable, src/grants.py check_callable, src/content.py
 * check_deploy_target). Each refusal is the conductor's own sentence. Nothing here changes for a controller, and a
 * conductor that does not yet report `adopted` on its rows refuses as before, so nothing is hidden against it.
 * Pure: node:test imports it directly.
 */

import type { CanisterRow } from './api';

/** The management canister, the ICP ledger, the cycles minting canister and the cycles ledger (src/canisters.py SYSTEM). */
export const SYSTEM_CANISTERS: readonly string[] = [
  'aaaaa-aa', 'ryjl3-tyaaa-aaaaa-aaaba-cai', 'rkp4c-7iaaa-aaaaa-aaaca-cai', 'um5iw-rqaaa-aaaaq-qaaba-cai',
];
const GOVERNANCE_WASMS = ['orchestration-baton@', 'orchestration-multisig@'];

export interface RefusalContext {
  /** The caller is an IC controller of the conductor: it is refused nothing below. */
  isController: boolean;
  conductorId: string;
  storeId: string;
  frontendId: string;
  multisigId: string;
  /** The caller holds canister.deploy on the whole orchestra: it may deploy content onto the conductor's page. */
  deploysOrchestraWide?: boolean;
}

export type ConductorAct = 'call' | 'browse' | 'start' | 'stop' | 'snapshot' | 'restore' | 'deploy' | 'bundle' | 'destroy';

type Row = Pick<CanisterRow, 'name' | 'canister_id' | 'wasm' | 'kind'> & { adopted?: boolean; vouched?: boolean };

/** A Baton or a multisig: it governs others and acts on its own proposals and approvals. */
export function isGovernance(c: Row, ctx: RefusalContext): boolean {
  return GOVERNANCE_WASMS.some((p) => (c.wasm ?? '').startsWith(p)) || (!!c.canister_id && c.canister_id === ctx.multisigId);
}

/** A Baton or a multisig by its wasm, or an adopted canister whose code the conductor does not know. */
export function isGoverned(c: Row): boolean {
  return GOVERNANCE_WASMS.some((p) => (c.wasm ?? '').startsWith(p)) || (!!c.adopted && !c.wasm);
}

/** The canisters no stand holds: the system canisters, the conductor, its store, its page and the orchestra's multisig. */
export function neverOwn(ctx: RefusalContext): Set<string> {
  return new Set([...SYSTEM_CANISTERS, ctx.conductorId, ctx.storeId, ctx.frontendId, ctx.multisigId].filter(Boolean));
}

/** A canister the conductor created, or one a controller of the conductor adopted. */
export function isStandsOwn(c: Row, ctx: RefusalContext): boolean {
  return !!c.canister_id && (!c.adopted || !!c.vouched) && !neverOwn(ctx).has(c.canister_id);
}

const VERB: Record<'start' | 'stop' | 'snapshot' | 'restore' | 'deploy' | 'destroy', string> = {
  start: 'start', stop: 'stop', snapshot: 'snapshot', restore: 'restore', deploy: 'install code on', destroy: 'destroy',
};

/** check_reached: anyone but a controller of the conductor calls, browses, starts, stops, snapshots or restores through
 * the conductor only a stand's own canister that runs code the conductor knows, and not a Baton or a multisig. The
 * conductor also knows a Baton by the ids it keeps, which rows do not show; a row registered again with no code is
 * refused here as an adopted canister. */
function reachedRefusal(what: string, c: Row, ctx: RefusalContext): string | null {
  if (ctx.isController || (!isGoverned(c) && !isGovernance(c, ctx) && isStandsOwn(c, ctx))) return null;
  return `'${c.name}' is a Baton, a multisig, an adopted canister or one of the conductor's own canisters: only a controller of the conductor may ${what} it through the conductor`;
}

/** The conductor's refusal of `act` on `c` for this caller, or null when it would go ahead. */
export function conductorRefusal(act: ConductorAct, c: Row, ctx: RefusalContext): string | null {
  const name = c.name;
  if (act === 'call' || act === 'browse') return reachedRefusal(act, c, ctx);
  if (act === 'bundle') {
    if (c.kind !== 'frontend') return `'${name}' is a ${c.kind}: content goes onto a frontend`;
    if (!!c.canister_id && c.canister_id === ctx.storeId) {
      return `'${name}' is the orchestra's store: a bundle deployed onto it would take the place of everything it keeps`;
    }
    if (ctx.isController || isStandsOwn(c, ctx)) return null;
    if (!!c.canister_id && c.canister_id === ctx.frontendId && ctx.deploysOrchestraWide) return null;
    return `'${name}' is not its stand's own (one somebody registered, or one of the conductor's): only a controller of the conductor deploys content onto it`;
  }
  if (act === 'deploy' && !c.canister_id) return `'${name}' cannot be deployed from here`;
  const what = VERB[act];
  if (c.canister_id && c.canister_id === ctx.conductorId) return `'${name}' is the conductor's own canister: it does not ${what} itself`;
  if (ctx.isController) return null;
  if (isGovernance(c, ctx)) {
    return `'${name}' is a Baton or a multisig: only a controller of the conductor may ${what} it here; anyone else goes through its proposals`;
  }
  if (act === 'start' || act === 'stop' || act === 'snapshot' || act === 'restore') return reachedRefusal(act, c, ctx);
  if (act === 'deploy' && isGoverned(c)) return `'${name}' is an adopted canister: only a controller of the conductor installs code on it`;
  // check_destroyable: anyone but a controller destroys a stand's own canisters only.
  if (act === 'destroy' && (neverOwn(ctx).has(c.canister_id) || !isStandsOwn(c, ctx))) {
    return `'${name}' is not its stand's own (one of the conductor's, or one somebody registered): only a controller of the conductor destroys it`;
  }
  return null;
}

/** The refusal of installing the wasm `key` on `c` (canister_upgrade, deployment_start): the canister rule above, then a
 * Baton's or a multisig's code, which only a controller of the conductor installs. */
export function deployRefusal(key: string, c: Row, ctx: RefusalContext): string | null {
  const refused = conductorRefusal('deploy', c, ctx);
  if (refused || ctx.isController) return refused;
  if (GOVERNANCE_WASMS.some((p) => key.startsWith(p))) {
    return `${key} is a Baton's or a multisig's code: only a controller of the conductor installs it on '${c.name}'`;
  }
  return null;
}

/** call_canister's refusal of `method` on `c`: a `__` method for everyone, then the canister rule above. */
export function callRefusal(method: string, c: Row, ctx: RefusalContext): string | null {
  if (method.startsWith('__')) return '__ methods cannot be called here';
  return conductorRefusal('call', c, ctx);
}

/** The canisters a stand deploy installs on (canister_upgrade with a stand): its members but the conductor itself, a
 * Baton, a multisig and an adopted canister whose code the conductor does not know. */
export function standDeployTargets<T extends Row>(canisters: T[], ctx: RefusalContext): T[] {
  return canisters.filter((c) => !!c.canister_id && c.canister_id !== ctx.conductorId && !isGoverned(c) && !isGovernance(c, ctx));
}

/** The refusal of deploying the wasm `key` onto the stand `stand`, or null: no member to deploy, else the first member's. */
export function standDeployRefusal(key: string, stand: string, canisters: Row[], ctx: RefusalContext): string | null {
  const targets = standDeployTargets(canisters, ctx);
  if (!targets.length) return `stand '${stand}' has no canister the conductor upgrades`;
  for (const c of targets) {
    const refused = deployRefusal(key, c, ctx);
    if (refused) return refused;
  }
  return null;
}
