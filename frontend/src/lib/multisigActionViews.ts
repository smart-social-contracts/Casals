/**
 * The approval view of each multisig (platform committee) action: every field of
 * the action, shown the way the multisig executes it (approvalView.ts holds the
 * rule). `MULTISIG_ACTION_SPECS` names the fields of each variant;
 * multisigActionViews.test.ts compares them with multisig.did and with the
 * client's IDL, so a field added to an action fails the tests until it is shown.
 * Pure: node:test imports it directly.
 */

import {
  accountFor,
  asRecord,
  candidArgRows,
  child,
  finishView,
  principalOf,
  rawRow,
  rawText,
  row,
  shownText,
  startWalk,
  textField,
  warn,
  type ApprovalBlock,
  type ApprovalRow,
  type ApprovalView,
  type Spec,
  type Walk,
} from './approvalView.ts';
import { bytesToHex, hasUnseenCharacters, quoteText } from './candidText.ts';
import { sha256Hex } from './sha256.ts';

export interface MultisigViewContext {
  /** The conductor's canister id: where destroyed canisters' cycles belong, and the only content_deploy target. */
  conductorId?: string;
  /** The store Casals uses (orchestra.store_id). */
  storeId?: string;
  /** Casals' canister rows: names, frontends' current bundles, recorded controllers. */
  canisters?: Array<{ canister_id: string; name: string; stand?: string; content?: string; controllers?: string[] }>;
  /** The store catalog. */
  wasms?: Array<{ key: string; path: string; sha256: string }>;
}

const DEPLOY_METHOD = 'content_deploy';

function idText(value: unknown): string {
  const p = principalOf(value);
  if (p) return p;
  return typeof value === 'string' ? value.trim() : '';
}

function nameOf(ctx: MultisigViewContext, id: string): string {
  if (ctx.conductorId && id === ctx.conductorId) return `${id} — the Casals conductor`;
  if (ctx.storeId && id === ctx.storeId) return `${id} — the Casals store`;
  const c = (ctx.canisters ?? []).find((x) => x.canister_id === id);
  return c ? `${id} — ${c.name}${c.stand ? ` (stand ${c.stand})` : ''}` : id;
}

function principalField(ctx: MultisigViewContext, label: string, note?: string) {
  return (value: unknown, at: Walk): ApprovalRow[] => {
    const id = idText(value);
    if (!id) return [rawRow(at, value, `${label} should be a principal`)];
    return [row(at, label, nameOf(ctx, id), note ? { note } : {})];
  };
}

function principalListField(ctx: MultisigViewContext, label: string, opts: { warnIfAny?: string; warnIfEmpty?: string; note?: string } = {}) {
  return (value: unknown, at: Walk): ApprovalRow[] => {
    if (!Array.isArray(value)) return [rawRow(at, value, `${label} should be a list of principals`)];
    const ids = value.map(idText);
    if (ids.some((id) => !id)) return [rawRow(at, value, `${label} holds something that is not a principal`)];
    const text = ids.length ? ids.map((id) => nameOf(ctx, id)).join('\n') : '(none)';
    if (!ids.length && opts.warnIfEmpty) return [warn(at, label, text, opts.warnIfEmpty)];
    if (ids.length && opts.warnIfAny) return [warn(at, label, text, opts.warnIfAny, { long: ids.length > 3 })];
    return [row(at, label, text, { long: ids.length > 3, ...(opts.note ? { note: opts.note } : {}) })];
  };
}

function bytesOf(value: unknown): Uint8Array | null {
  if (value instanceof Uint8Array) return value;
  if (Array.isArray(value) && value.every((n) => typeof n === 'number' && n >= 0 && n < 256)) return Uint8Array.from(value);
  return null;
}

function moduleRows(ctx: MultisigViewContext, at: Walk, value: unknown, label: string): ApprovalRow[] {
  const bytes = bytesOf(value);
  if (!bytes) return [rawRow(at, value, `${label} should be bytes`)];
  const sha = sha256Hex(bytes);
  const rows = [row(at, `${label} sha256`, sha, { note: `${bytes.length.toLocaleString('en-US')} bytes. This is the code the canister will run.` })];
  const match = (ctx.wasms ?? []).filter((w) => w.sha256 === sha);
  if (match.length) rows.push(row(at, 'Catalog', `${match.map((w) => w.key).join(', ')} (same sha256)`));
  else rows.push(warn(at, 'Catalog', ctx.wasms ? 'no catalog entry has this sha256' : 'catalog not loaded',
    'This module matches no wasm in Casals\' catalog: compare its sha256 with the release you expect before approving.'));
  return rows;
}

function cyclesTo(ctx: MultisigViewContext) {
  return (value: unknown, at: Walk): ApprovalRow[] => {
    const id = idText(value);
    if (!id) return [rawRow(at, value, 'casals_backend should be a principal')];
    const note = 'The multisig sends almost all cycles of each destroyed canister to this principal.';
    if (!ctx.conductorId) return [warn(at, 'Cycles go to', id, `${note} The conductor's id is not known here, so it could not be compared.`)];
    if (id !== ctx.conductorId) {
      return [warn(at, 'Cycles go to', nameOf(ctx, id), `${note} It is not the Casals conductor (${ctx.conductorId}): the cycles would not return to the Casals treasury.`)];
    }
    return [row(at, 'Cycles go to', nameOf(ctx, id), { note })];
  };
}

function boolField(label: string) {
  return (value: unknown, at: Walk): ApprovalRow[] => typeof value === 'boolean' ? [row(at, label, value ? 'yes' : 'no')] : [rawRow(at, value, `${label} should be true or false`)];
}

function natField(label: string) {
  return (value: unknown, at: Walk): ApprovalRow[] => {
    if (typeof value === 'bigint' || typeof value === 'number') return [row(at, label, value.toString())];
    return [rawRow(at, value, `${label} should be a number`)];
  };
}

function prettyJson(value: unknown, at: Walk, label: string, note?: string): ApprovalRow[] {
  if (typeof value !== 'string') return [rawRow(at, value, `${label} should be text`)];
  let shown = value;
  try {
    shown = JSON.stringify(JSON.parse(value), null, 2);
  } catch {
    // shown as written
  }
  if (hasUnseenCharacters(shown.replace(/[\n\t]/g, ''))) shown = quoteText(value);
  return [row(at, label, shown || '(empty)', { long: true, ...(note ? { note } : {}) })];
}

/** What a content_deploy argument will do on the conductor (src/content.py). */
function deployRows(ctx: MultisigViewContext, at: Walk, argJson: unknown): ApprovalRow[] {
  if (typeof argJson !== 'string') return [];
  let a: Record<string, unknown> | null;
  try {
    a = asRecord(JSON.parse(argJson));
  } catch {
    return [warn(at, 'Deploy', 'the argument is not JSON', 'The conductor refuses an argument that is not JSON.')];
  }
  if (!a) return [warn(at, 'Deploy', 'the argument is not a JSON object', 'The conductor refuses it.')];
  const rows: ApprovalRow[] = [];
  const frontend = typeof a.canister === 'string' ? a.canister : '';
  const c = (ctx.canisters ?? []).find((x) => x.name === frontend || x.canister_id === frontend);
  rows.push(row(at, 'Frontend', frontend ? shownText(frontend) : rawText(a.canister)));
  if (!Object.prototype.hasOwnProperty.call(a, 'namespace')) {
    rows.push(row(at, 'Bundle', `the frontend's current bundle${c?.content ? `: ${shownText(c.content)}` : ''}`,
      { note: 'No namespace: the conductor redeploys what the frontend serves now.' }));
  } else if (typeof a.namespace !== 'string' || !a.namespace.trim()) {
    rows.push(warn(at, 'Bundle', `NONE (namespace ${rawText(a.namespace)})`,
      'An empty or missing-value namespace ships no store files: the conductor deletes every file on the frontend except its per-deployment ones.'));
  } else {
    const ns = a.namespace;
    rows.push(hasUnseenCharacters(ns) ? warn(at, 'Bundle', quoteText(ns), 'The namespace holds characters that do not print as themselves.') : row(at, 'Bundle', ns));
  }
  if (typeof a.bundle_sha256 === 'string' && a.bundle_sha256.trim()) {
    rows.push(row(at, 'Bundle sha256', a.bundle_sha256, { note: 'The conductor refuses to write if the store bundle no longer has this hash.' }));
  } else {
    rows.push(warn(at, 'Bundle sha256', 'not pinned', 'Without bundle_sha256 the conductor ships whatever the store holds when the proposal runs.'));
  }
  return rows;
}

export const MULTISIG_BLURBS: Record<string, string> = {
  ManageSigners: 'Add or remove committee signers, or change how many approvals a proposal needs.',
  SetCanisterControllers: 'Replace the whole Internet Computer controller list of a canister with the list below.',
  UpdateBatonSettings: 'Add or remove Internet Computer controllers of a Baton canister.',
  AddCommander: 'Make a principal a commander of a Baton, with the capabilities below.',
  RemoveCommander: 'Remove a commander from a Baton.',
  SetPolicy: 'Replace the Baton\'s commander policy: which delegates may add commanders without a proposal, and which capabilities they may give.',
  UpgradeBaton: 'Install the module below on a Baton canister, with the argument below.',
  DestroyStand: 'Destroy every canister of a stand, sending their cycles to the principal below, then delete the stand.',
  DestroyCanister: 'Destroy a canister, sending its cycles to the principal below.',
  DestroyCanisters: 'Destroy the listed canisters, sending their cycles to the principal below.',
  ApplySheet: 'Apply a planned sheet on the Casals backend.',
  CallCanister: 'Call a method on another canister as the committee.',
  UpgradeCanister: 'Install a sha256-pinned module from a store onto a canister this committee controls, with the argument below.',
};

/** The fields of each action, in the order the page shows them. */
export function multisigActionSpecs(ctx: MultisigViewContext): Record<string, Spec> {
  return {
    UpgradeBaton: {
      baton_id: principalField(ctx, 'Baton'),
      wasm_module: (v, at) => moduleRows(ctx, at, v, 'Module'),
      arg: (v, at) => candidArgRows(at, 'Install argument', v, 'The Baton\'s post_upgrade'),
    },
    UpdateBatonSettings: {
      baton_id: principalField(ctx, 'Baton'),
      add_controllers: principalListField(ctx, 'Add controllers', { warnIfAny: 'These principals become controllers of the Baton: they can replace its code.' }),
      remove_controllers: principalListField(ctx, 'Remove controllers'),
    },
    SetCanisterControllers: {
      canister_id: principalField(ctx, 'Canister'),
      controllers: principalListField(ctx, 'Controllers after', {
        warnIfEmpty: 'An empty list leaves the canister with no controller: nobody can upgrade, top up through it or delete it again.',
        note: 'The whole list: every controller not named here is removed.',
      }),
    },
    AddCommander: {
      baton_id: principalField(ctx, 'Baton'),
      commander: principalField(ctx, 'Commander'),
      capabilities: (v, at) => {
        if (!Array.isArray(v)) return [rawRow(at, v, 'capabilities should be a list')];
        const caps = v.map((c) => shownText(String(c)));
        return caps.includes('*')
          ? [warn(at, 'Capabilities', caps.join('\n'), 'The capability * gives every capability, including future ones.')]
          : [row(at, 'Capabilities', caps.join('\n') || '(none)')];
      },
    },
    RemoveCommander: {
      baton_id: principalField(ctx, 'Baton'),
      commander: principalField(ctx, 'Commander'),
    },
    SetPolicy: {
      baton_id: principalField(ctx, 'Baton'),
      policy_json: (v, at) => prettyJson(v, at, 'Commander policy', 'Sent to the Baton\'s set_commander_policy as written.'),
    },
    ManageSigners: {
      add: principalListField(ctx, 'Add signers', { warnIfAny: 'Each new signer can propose and approve committee actions.' }),
      remove: principalListField(ctx, 'Remove signers'),
      new_threshold: (v, at) => {
        if (Array.isArray(v)) return v.length ? natField('New threshold')(v[0], at) : [row(at, 'New threshold', 'unchanged')];
        return [rawRow(at, v, 'new_threshold should be an optional number')];
      },
    },
    DestroyStand: {
      stand: textField('Stand'),
      casals_backend: cyclesTo(ctx),
    },
    DestroyCanister: {
      canister_id: principalField(ctx, 'Canister'),
      casals_backend: cyclesTo(ctx),
    },
    DestroyCanisters: {
      canister_ids: principalListField(ctx, 'Canisters'),
      casals_backend: cyclesTo(ctx),
    },
    ApplySheet: {
      casals_backend: (v, at) => {
        const id = idText(v);
        if (!id) return [rawRow(at, v, 'casals_backend should be a principal')];
        return ctx.conductorId && id !== ctx.conductorId
          ? [warn(at, 'Applied on', nameOf(ctx, id), `Not the Casals conductor (${ctx.conductorId}).`)]
          : [row(at, 'Applied on', nameOf(ctx, id))];
      },
      plan_hash: textField('Plan hash'),
      confirm_destructive: boolField('Allows destructive steps'),
      max_items: natField('Max items'),
    },
    CallCanister: {
      canister: (v, at) => {
        const id = idText(v);
        if (!id) return [rawRow(at, v, 'canister should be a principal')];
        return [row(at, 'Calls canister', nameOf(ctx, id))];
      },
      method: textField('Method'),
      arg_json: (v, at) => prettyJson(v, at, 'Argument', 'Sent as one text argument, as written.'),
    },
    UpgradeCanister: {
      canister_id: principalField(ctx, 'Canister'),
      store: (v, at) => {
        const id = idText(v);
        if (!id) return [rawRow(at, v, 'store should be a principal')];
        const note = 'The multisig streams the module from this canister.';
        if (ctx.storeId && id !== ctx.storeId) {
          return [warn(at, 'Store', nameOf(ctx, id), `${note} It is not the Casals store (${ctx.storeId}).`)];
        }
        return [row(at, 'Store', nameOf(ctx, id), { note })];
      },
      key: textField('Store key'),
      sha256: (v, at) => {
        const bytes = bytesOf(v);
        if (!bytes) return [rawRow(at, v, 'sha256 should be bytes')];
        return [row(at, 'Module sha256', bytesToHex(bytes), { note: 'install_chunked_code refuses a module with another hash.' })];
      },
      arg: (v, at) => candidArgRows(at, 'Install argument', v, 'The canister'),
      wasm_memory_keep: boolField('Keep Wasm memory'),
    },
  };
}

export function multisigActionKind(action: unknown): string {
  const rec = asRecord(action);
  return rec ? Object.keys(rec)[0] ?? '' : '';
}

function summaryOf(ctx: MultisigViewContext, kind: string, p: Record<string, unknown>): string {
  const id = (v: unknown) => {
    const t = idText(v);
    const c = (ctx.canisters ?? []).find((x) => x.canister_id === t);
    return c ? c.name : t || '—';
  };
  switch (kind) {
    case 'AddCommander': return `Add commander ${id(p.commander)} on ${id(p.baton_id)}`;
    case 'RemoveCommander': return `Remove commander ${id(p.commander)} from ${id(p.baton_id)}`;
    case 'SetCanisterControllers': return `Set controllers on ${id(p.canister_id)}`;
    case 'UpdateBatonSettings': return `Change controllers of Baton ${id(p.baton_id)}`;
    case 'SetPolicy': return `Set commander policy on ${id(p.baton_id)}`;
    case 'UpgradeBaton': return `Upgrade Baton ${id(p.baton_id)}`;
    case 'ManageSigners': return 'Manage signers';
    case 'DestroyStand': return `Destroy stand ${String(p.stand ?? '—')}`;
    case 'DestroyCanister': return `Destroy canister ${id(p.canister_id)}`;
    case 'DestroyCanisters': {
      const ids = Array.isArray(p.canister_ids) ? p.canister_ids : [];
      return ids.length === 1 ? `Destroy canister ${id(ids[0])}` : `Destroy ${ids.length} canisters`;
    }
    case 'ApplySheet': return `Apply sheet ${String(p.plan_hash ?? '').slice(0, 12) || '—'}`;
    case 'CallCanister': {
      const method = String(p.method ?? '—');
      const target = idText(p.canister);
      if (method === DEPLOY_METHOD && ctx.conductorId && target === ctx.conductorId) {
        try {
          const a = asRecord(JSON.parse(String(p.arg_json ?? '')));
          const fe = typeof a?.canister === 'string' ? a.canister : '—';
          const ns = a && Object.prototype.hasOwnProperty.call(a, 'namespace')
            ? (typeof a.namespace === 'string' && a.namespace.trim() ? ` from ${shownText(a.namespace)}` : ' with NO bundle (deletes its files)')
            : ' (its current bundle)';
          return `Deploy frontend bundle → ${fe}${ns}`;
        } catch {
          // falls through to the plain call
        }
      }
      return `Call ${method} on ${id(p.canister)}`;
    }
    case 'UpgradeCanister': {
      const key = String(p.key ?? '');
      return `Upgrade ${id(p.canister_id)} to ${key.slice(key.lastIndexOf('/') + 1) || '—'}`;
    }
    default: return kind || 'unknown';
  }
}

/** The approval view of a committee action: summary, blurb, warnings and every field. */
export function multisigActionView(action: unknown, ctx: MultisigViewContext = {}): ApprovalView {
  const kind = multisigActionKind(action);
  const at = startWalk();
  const rec = asRecord(action);
  const payload = rec && kind ? rec[kind] : undefined;
  const p = asRecord(payload) ?? {};
  const specs = multisigActionSpecs(ctx);
  const spec = specs[kind];
  const blocks: ApprovalBlock[] = [];
  const extra: string[] = [];
  let blurb = MULTISIG_BLURBS[kind] ?? '';
  if (!spec) {
    blocks.push({ title: kind || 'Action', rows: [rawRow(child(at, kind || 'action'), payload ?? action, `this page does not know the action ${kind || '(none)'}`)] });
    extra.push(`This page does not know the action ${kind || '(none)'}: it is shown as sent.`);
  } else {
    const rows = accountFor(payload, spec, at);
    if (kind === 'CallCanister' && String(p.method ?? '') === DEPLOY_METHOD) {
      const target = idText(p.canister);
      if (ctx.conductorId && target === ctx.conductorId) {
        blurb = 'Publish a frontend bundle from the store onto an asset canister, through the conductor\'s content_deploy.';
        rows.push(...deployRows(ctx, child(at, 'arg_json'), p.arg_json));
      } else {
        rows.push(warn(child(at, 'canister'), 'Not the conductor', nameOf(ctx, target),
          `The method is named ${DEPLOY_METHOD}, but the call goes to ${target}, not the Casals conductor: what it does is up to that canister.`));
      }
    }
    if (kind === 'SetCanisterControllers') {
      const id = idText(p.canister_id);
      const recorded = (ctx.canisters ?? []).find((c) => c.canister_id === id)?.controllers;
      if (recorded && Array.isArray(p.controllers)) {
        const after = p.controllers.map(idText);
        const removed = recorded.filter((c) => !after.includes(c));
        const added = after.filter((c) => !recorded.includes(c));
        rows.push(row(child(at, 'controllers'), 'Change against Casals\' record',
          `adds: ${added.map((x) => nameOf(ctx, x)).join(', ') || 'none'}\nremoves: ${removed.map((x) => nameOf(ctx, x)).join(', ') || 'none'}`,
          { note: 'Casals\' record of the controllers can be out of date: the list above is what the canister will have.' }));
      }
    }
    blocks.push({ title: kind, rows });
  }
  return finishView(kind, summaryOf(ctx, kind, p), blurb, blocks, at, extra);
}

/** The field names of each action, for the coverage tests. */
export function multisigSpecFields(): Record<string, string[]> {
  return Object.fromEntries(Object.entries(multisigActionSpecs({})).map(([k, s]) => [k, Object.keys(s)]));
}
