/**
 * The approval view of each kind of Baton action: every field of the payload the
 * Baton executes, shown the way the Baton reads it (approvalView.ts holds the rule).
 * The specs below name, per level of each payload, the fields the Baton reads;
 * batonActionViews.test.ts compares them with the Baton's code, so a field the
 * Baton starts reading fails the tests until this page shows it.
 * Pure: no agent or canister calls, so node:test imports it directly.
 */

import {
  accountFor,
  asRecord,
  base64ContentRows,
  batonFlag,
  candidArgRows,
  child,
  finishView,
  flagText,
  listOf,
  jsonTextRows,
  nsText,
  nsWithDigits,
  prefixed,
  pythonTruthy,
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

export const ACTION_MANAGED_UPGRADE = 'managed_upgrade';
export const ACTION_ASSET_PROVISION = 'managed_asset_provision';
export const ACTION_RELEASE = 'stand_release';
export const ACTION_SNAPSHOT_RESTORE = 'snapshot_restore';
export const ACTION_CONTROLLER_GRANT = 'controller_grant';

/** The Baton's defaults (packages/orchestration/baton/src/config.py, release.py). */
export const BATON_DEFAULT_SNAPSHOTS_KEEP = 2;
export const BATON_DEFAULT_COPY_PATHS = ['/.well-known/ic-domains', '/.well-known/ii-alternative-origins'];
/** The maintenance page Casals itself proposes (src/batons.py MAINTENANCE_WASMS). */
export const CASALS_MAINTENANCE_WASM = 'casals-maintenance@1.0.1';

export interface BatonActionRecord {
  action_id?: string;
  action_type?: string;
  status?: string;
  approval_path?: string;
  affected_canisters?: string[];
  payload?: unknown;
  /** A list summary the Baton shortened to fit its slot: never the action to judge. */
  summary_cut?: boolean;
}

export interface KnownCanister {
  canister_id: string;
  name: string;
  stand?: string;
  kind?: string;
  tags?: string[];
  wasm?: string;
  wasm_hash?: string;
}

export interface KnownWasm {
  key: string;
  path: string;
  sha256: string;
}

export interface KnownSnapshot {
  id: string;
  taken_at?: number;
  size?: number;
  label?: string;
}

export interface BatonViewContext {
  /** Casals' canister rows: name the ids a payload gives, and check a member's role against Casals' record. */
  canisters?: KnownCanister[];
  /** The store catalog: what a wasm key names, and its sha256. */
  wasms?: KnownWasm[];
  /** Snapshots by canister id, for a restore: when each was taken, how big, by what. */
  snapshots?: Record<string, KnownSnapshot[]>;
  /** The Baton's own settings, for the defaults a payload leaves out. */
  config?: { snapshots_keep?: number; bake_window_seconds?: number };
}

/** The kind the Baton runs the action as: a record without `action_type` runs as a managed upgrade (main.py). */
export function batonKindOf(action: BatonActionRecord): string {
  return (action.action_type ?? '').trim() || ACTION_MANAGED_UPGRADE;
}

// ── shared pieces ────────────────────────────────────────────────────────────

function roleOf(c: KnownCanister): string {
  const tag = (c.tags ?? []).find((t) => typeof t === 'string' && t.startsWith('role:'));
  if (tag) return tag.slice(5);
  const prefix = `${c.stand ?? ''}-`;
  return c.stand && c.name.startsWith(prefix) ? c.name.slice(prefix.length) : c.name;
}

function known(ctx: BatonViewContext, cid: string): KnownCanister | undefined {
  return (ctx.canisters ?? []).find((c) => c.canister_id === cid);
}

function canisterName(ctx: BatonViewContext, cid: string): string {
  const c = known(ctx, cid);
  if (!c) return cid;
  return `${cid} — ${c.name}${c.stand ? ` (stand ${c.stand})` : ''}`;
}

const normPath = (p: string) => p.replace(/^\/+/, '');

function catalogByPath(ctx: BatonViewContext, path: string): KnownWasm | undefined {
  const want = normPath(path);
  return (ctx.wasms ?? []).find((w) => normPath(w.path) === want);
}

/**
 * Said once, among the warnings, when the page has not got Casals' records to compare with (the read failed, the
 * reader may not read them, or it has not returned): what was not compared never looks as if it had been.
 */
export const NOT_COMPARED_CANISTERS =
  'Casals\' records of its canisters could not be read: no canister id here is compared with them, so a canister Casals does not know, or a role or kind that is another canister\'s, is not flagged.';
export const NOT_COMPARED_CATALOG =
  'Casals\' catalog could not be read: no store path, sha256 or key here is compared with it.';

function canisterRows(ctx: BatonViewContext): (value: unknown, at: Walk) => ApprovalRow[] {
  return (value, at) => {
    if (typeof value !== 'string' || !value.trim()) return [rawRow(at, value, 'a canister id should be text')];
    const cid = value.trim();
    if (!ctx.canisters) {
      at.warnings.push(NOT_COMPARED_CANISTERS);
    } else if (!known(ctx, cid)) {
      return [warn(at, 'Canister', cid, `${cid} is not a canister Casals knows.`)];
    }
    return [row(at, 'Canister', canisterName(ctx, cid))];
  };
}

function hashRow(label: string, note?: string) {
  return (value: unknown, at: Walk): ApprovalRow[] => {
    if (typeof value !== 'string') return [rawRow(at, value, `${label} should be hex text`)];
    return [row(at, label, value, note ? { note } : {})];
  };
}

function smokeSpec(): Spec {
  return {
    method: textField('Method'),
    arg: (value, at) => {
      if (value === null) return [row(at, 'Argument', '() — no argument')];
      if (typeof value !== 'string') {
        return [warn(at, 'Argument', rawText(value, at), 'The smoke-test argument is not text: the Baton sends Python\'s str() of it as one text value.')];
      }
      return value.trim()
        ? [warn(at, 'Argument', `(${JSON.stringify(value.trim())})`, 'The canister receives this text in the smoke-test call.', { long: value.length > 120 })]
        : [row(at, 'Argument', '() — no argument')];
    },
    must_contain: textField('Reply must contain'),
    must_not_contain: textField('Reply must not contain'),
  };
}

export const SMOKE_TEST_SPEC: Spec = smokeSpec();

function smokeRows(at: Walk, value: unknown): ApprovalRow[] {
  const rec = asRecord(value);
  if (value === null) return [row(at, 'Smoke test', 'none')];
  if (!rec) return [rawRow(at, value, 'smoke_test should be an object')];
  const method = typeof rec.method === 'string' ? rec.method.trim() : '';
  const arg = typeof rec.arg === 'string' ? rec.arg.trim() : '';
  const call = warn(at, 'Smoke test', `${method || '(no method)'}(${arg ? JSON.stringify(arg) : ''})`,
    'An update call the Baton makes as the canister\'s controller after the install: a controller-only method runs with this argument.');
  return [call, ...prefixed('Smoke test', accountFor(value, SMOKE_TEST_SPEC, at))];
}

export const APPROVAL_POLICY_SPEC: Spec = {
  threshold: (value, at) => [row(at, 'Approvals needed', rawText(value, at))],
  eligible: (value, at) => principalList(at, 'May approve', value),
  required: (value, at) => principalList(at, 'Must approve', value),
};

function principalList(at: Walk, label: string, value: unknown): ApprovalRow[] {
  if (!Array.isArray(value)) return [rawRow(at, value, `${label} should be a list`)];
  return [row(at, label, value.length ? value.map((p) => shownText(String(p))).join('\n') : '(none)', { long: value.length > 3 })];
}

function approvalPolicyField(): Spec[string] {
  return {
    show: (value, at) => {
      let policy: unknown = value;
      const asSent: ApprovalRow[] = [];
      if (typeof value === 'string') {
        asSent.push(...jsonTextRows(at, 'Approval policy, as sent', value));
        try {
          policy = JSON.parse(value);
        } catch {
          return asSent;
        }
      }
      const rows = [...asSent, ...prefixed('Approval policy', accountFor(policy, APPROVAL_POLICY_SPEC, at))];
      rows.unshift(row(at, 'Approval policy', 'this proposal\'s own',
        { note: 'The Baton takes it only when it is at least as strict as its configured policy; it refuses a laxer one.' }));
      return rows;
    },
    absent: (at) => [row(at, 'Approval policy', 'the Baton\'s configured policy')],
  };
}

function snapshotsKeepField(ctx: BatonViewContext): Spec[string] {
  const configured = ctx.config?.snapshots_keep;
  return {
    show: (value, at) => {
      const n = typeof value === 'number' ? value : typeof value === 'string' && /^\d+$/.test(value.trim()) ? Number(value) : NaN;
      if (!Number.isInteger(n)) return [rawRow(at, value, 'snapshots_keep should be a whole number')];
      const note = `When the action completes, the Baton deletes all but the newest ${n} snapshot${n === 1 ? '' : 's'} of every canister it touched, whoever took them.`;
      const usual = configured ?? BATON_DEFAULT_SNAPSHOTS_KEEP;
      return n < usual
        ? [warn(at, 'Snapshots kept', String(n), `${note} The Baton's own setting is ${usual}.`)]
        : [row(at, 'Snapshots kept', String(n), { note })];
    },
    absent: (at) => [row(at, 'Snapshots kept', configured != null ? `${configured} (the Baton's setting)` : 'the Baton\'s setting')],
  };
}

function bakeWindowField(ctx: BatonViewContext): Spec[string] {
  return {
    show: (value, at) => [row(at, 'Bake window', `${rawText(value, at)} s`, { note: 'The Baton waits this long after the change before it marks the action complete.' })],
    absent: (at) => [row(at, 'Bake window', ctx.config?.bake_window_seconds != null ? `${ctx.config.bake_window_seconds} s (the Baton's setting)` : 'the Baton\'s setting')],
  };
}

function storeFileChecks(ctx: BatonViewContext, at: Walk, path: string, hash: unknown, key?: unknown): ApprovalRow[] {
  const rows: ApprovalRow[] = [];
  if (!ctx.wasms) {
    at.warnings.push(NOT_COMPARED_CATALOG);
    return rows;
  }
  const entry = catalogByPath(ctx, path);
  if (ctx.wasms && !entry) {
    rows.push(warn(at, 'Catalog', `no catalog entry has the path ${path}`, `The Baton installs ${path}, a store file Casals' catalog does not list.`));
  } else if (entry && typeof hash === 'string' && entry.sha256 && entry.sha256 !== hash) {
    rows.push(warn(at, 'Catalog', `${entry.key} has sha256 ${entry.sha256}`, `The pinned sha256 is not the catalog's for ${path}.`));
  } else if (entry) {
    rows.push(row(at, 'Catalog', `${entry.key} (same path and sha256)`));
  }
  if (typeof key === 'string' && key.trim()) {
    const named = (ctx.wasms ?? []).find((w) => w.key === key.trim());
    if (ctx.wasms && (!named || normPath(named.path) !== normPath(path))) {
      rows.push(warn(at, 'Key', key, `The key ${key} is a label: the Baton installs ${path}${named ? `, while the catalog has ${key} at ${normPath(named.path)}` : ', and the catalog has no such key'}.`));
    }
  }
  return rows;
}

// ── managed_upgrade ──────────────────────────────────────────────────────────

function upgradeTargetSpec(ctx: BatonViewContext): Spec {
  return {
    canister_id: canisterRows(ctx),
    registry_namespace: textField('Store namespace'),
    registry_path: textField('Store path'),
    wasm_hash: hashRow('Installs module sha256', 'The Baton installs the store file only when its bytes have this sha256.'),
    wasm_key: (value, at) => [row(at, 'Catalog key', rawText(value, at).replace(/^"|"$/g, ''), { note: 'A label from Casals\' catalog: the Baton does not read it.' })],
    upgrade_memory_keep: {
      show: (value, at) => [row(at, 'Keep Wasm memory', flagText(value, batonFlag, at))],
      absent: (at) => [row(at, 'Keep Wasm memory', 'yes (the Baton\'s default)')],
    },
    upgrade_args_hex: {
      show: (value, at) => candidArgRows(at, 'Upgrade argument', value, 'The canister\'s post_upgrade'),
      absent: (at) => [row(at, 'Upgrade argument', 'none (no bytes)')],
    },
    expected_module_hash: hashRow('Module hash now', 'Pre-flight refuses the upgrade unless the canister runs this module.'),
    require_health: {
      show: (value, at) => [row(at, 'Health check after', flagText(value, batonFlag, at))],
      absent: (at) => [],
    },
    smoke_test: (value, at) => smokeRows(at, value),
  };
}

function upgradeTargetRows(ctx: BatonViewContext, item: unknown, at: Walk): ApprovalRow[] {
  const rows = accountFor(item, upgradeTargetSpec(ctx), at);
  const t = asRecord(item);
  if (t) {
    if (!Object.prototype.hasOwnProperty.call(t, 'require_health')) {
      const derived = Object.prototype.hasOwnProperty.call(t, 'upgrade_memory_keep') ? batonFlag(t.upgrade_memory_keep) : true;
      rows.push(row(child(at, 'require_health'), 'Health check after', `${derived ? 'yes' : 'no'} (from Keep Wasm memory, as the Baton reads a proposal without require_health)`));
    }
    const path = [t.registry_namespace, t.registry_path].every((v) => typeof v === 'string')
      ? `${String(t.registry_namespace).trim()}/${String(t.registry_path).trim()}` : '';
    if (path) rows.push(...storeFileChecks(ctx, at, path, t.wasm_hash, t.wasm_key));
  }
  return rows;
}

export function upgradePayloadSpec(ctx: BatonViewContext): Spec {
  return {
    targets: (value, at) => listOf(at, value, (item, here) => upgradeTargetRows(ctx, item, here)),
    snapshots_keep: snapshotsKeepField(ctx),
    bake_window_seconds: bakeWindowField(ctx),
    approval_policy: approvalPolicyField(),
    not_before: (value, at) => value === null ? [row(at, 'not_before', 'none')]
      : [warn(at, 'not_before', nsWithDigits(value, at), 'A managed upgrade does not wait for not_before: the Baton runs it as soon as it is approved. Only a stand release waits.')],
  };
}

// ── managed_asset_provision ──────────────────────────────────────────────────

export const EXTRA_FILE_SPEC: Spec = {
  key: textField('Key'),
  content_type: textField('Content type'),
  content_b64: (value, at) => base64ContentRows(at, 'Content', value),
};

function extraFilesRows(at: Walk, value: unknown, after: string): ApprovalRow[] {
  if (!Array.isArray(value)) return [rawRow(at, value, 'extra_files should be a list')];
  if (!value.length) return [row(at, 'Extra files', 'none')];
  const rows = [warn(at, 'Extra files', `${value.length} file${value.length === 1 ? '' : 's'}, contents below`,
    `Written ${after}, with no hash pinned: an extra file replaces a bundle file with the same key.`)];
  value.forEach((f, i) => {
    const here = child(at, i);
    const key = typeof asRecord(f)?.key === 'string' ? String(asRecord(f)!.key) : `#${i + 1}`;
    rows.push(...prefixed(`Extra file ${shownText(key)}`, accountFor(f, EXTRA_FILE_SPEC, here)));
  });
  return rows;
}

function manifestRows(at: Walk, value: unknown, note: string): ApprovalRow[] {
  const rec = asRecord(value);
  if (value === null) return [row(at, 'Files', 'the store\'s files at the time of the proposal')];
  if (!rec) return [rawRow(at, value, 'a manifest should be a {path: sha256} object')];
  const lines = Object.entries(rec).map(([p, sha]) => `${shownText(p)}  ${typeof sha === 'string' ? sha : rawText(sha)}`);
  return [row(at, 'Files', `${lines.length} file${lines.length === 1 ? '' : 's'}\n${lines.join('\n')}`, { long: true, note })];
}

function contentTypesRows(at: Walk, value: unknown): ApprovalRow[] {
  const rec = asRecord(value);
  if (value === null) return [row(at, 'Content types', 'the store\'s')];
  if (!rec) return [rawRow(at, value, 'content_types should be a {path: content type} object')];
  const lines = Object.entries(rec).map(([p, t]) => `${shownText(p)}  ${typeof t === 'string' ? shownText(t) : rawText(t, at)}`);
  return [row(at, 'Content types', `${lines.length} file${lines.length === 1 ? '' : 's'}\n${lines.join('\n')}`,
    { long: true, note: 'Each file is served with this type, pinned when the proposal was filed.' })];
}

function principalsRows(at: Walk, label: string, value: unknown, note: string): ApprovalRow[] {
  if (!Array.isArray(value)) return [rawRow(at, value, `${label} should be a list`)];
  if (!value.length) return [row(at, label, 'none')];
  return [warn(at, label, value.map((p) => shownText(String(p))).join('\n'), note)];
}

function assetTargetSpec(ctx: BatonViewContext): Spec {
  return {
    canister_id: canisterRows(ctx),
    bundle_namespace: textField('Bundle'),
    manifest: (value, at) => manifestRows(at, value,
      'Only these files are written, each pinned to its sha256. Files already on the canister that are not listed stay as they are.'),
    content_types: (value, at) => contentTypesRows(at, value),
    extra_files: (value, at) => extraFilesRows(at, value, 'after the bundle'),
    grant_commit: (value, at) => principalsRows(at, 'Grant Commit to', value,
      'These principals get Commit permission on the asset canister: they can change its files later, without a proposal.'),
  };
}

export function assetPayloadSpec(ctx: BatonViewContext): Spec {
  return {
    targets: (value, at) => listOf(at, value, (item, here) => accountFor(item, assetTargetSpec(ctx), here)),
    approval_policy: approvalPolicyField(),
  };
}

// ── stand_release ────────────────────────────────────────────────────────────

export const RELEASE_INFO_SPEC: Spec = {
  label: textField('Release'),
  product: textField('Product', 'For the record: the Baton uses only the label.'),
  version: textField('Version', 'For the record: the Baton uses only the label.'),
  manifest_sha256: textField('Release manifest sha256', 'For the record: the Baton does not check it.'),
};

function wasmRefSpec(): Spec {
  return {
    key: (value, at) => [row(at, 'Catalog key', rawText(value, at).replace(/^"|"$/g, ''), { note: 'A label: the Baton installs namespace/path, not this key.' })],
    namespace: textField('Store namespace'),
    path: textField('Store path'),
    module_hash: hashRow('Module sha256', 'The Baton installs the store file only when its bytes have this sha256.'),
    memory_keep: {
      show: (value, at) => [row(at, 'Keep Wasm memory', flagText(value, pythonTruthy, at))],
      absent: (at) => [row(at, 'Keep Wasm memory', 'no')],
    },
    arg_hex: {
      show: (value, at) => value === null ? [row(at, 'Install argument', 'none (no bytes)')] : candidArgRows(at, 'Install argument', value, 'The canister'),
      absent: (at) => [row(at, 'Install argument', 'none (no bytes)')],
    },
  };
}

export const WASM_REF_SPEC: Spec = wasmRefSpec();

function wasmRefRows(ctx: BatonViewContext, at: Walk, value: unknown, prefix: string): ApprovalRow[] {
  if (value === null) return [row(at, prefix, 'unchanged')];
  const rows = prefixed(prefix, accountFor(value, WASM_REF_SPEC, at));
  const ref = asRecord(value);
  if (ref && typeof ref.namespace === 'string' && typeof ref.path === 'string') {
    rows.push(...prefixed(prefix, storeFileChecks(ctx, at, `${ref.namespace.trim()}/${ref.path.trim()}`, ref.module_hash, ref.key)));
  }
  return rows;
}

export const PROPS_ENTRY_SPEC: Spec = {
  headers: (value, at) => {
    const rec = asRecord(value);
    if (!rec) return [rawRow(at, value, 'headers should be an object')];
    const lines = Object.entries(rec).map(([k, v]) => `${shownText(k)}: ${typeof v === 'string' ? shownText(v) : rawText(v)}`);
    return [warn(at, 'Response headers', lines.join('\n') || '(none)', 'The frontend serves this file with these headers.', { long: lines.length > 2 })];
  },
  max_age: (value, at) => [row(at, 'max_age', rawText(value, at))],
  enable_aliasing: (value, at) => [row(at, 'Aliasing', rawText(value, at))],
  allow_raw_access: (value, at) => [row(at, 'Raw access', rawText(value, at))],
};

function propsRows(at: Walk, value: unknown): ApprovalRow[] {
  const rec = asRecord(value);
  if (!rec) return [rawRow(at, value, 'props should be a {key: properties} object')];
  const keys = Object.keys(rec);
  if (!keys.length) return [row(at, 'File properties', 'none')];
  return keys.flatMap((k) => prefixed(`Properties of ${shownText(k)}`, accountFor(rec[k], PROPS_ENTRY_SPEC, child(at, k))));
}

export const BUNDLE_SPEC: Spec = {
  namespace: textField('Bundle'),
  manifest: (value, at) => manifestRows(at, value, 'The Baton ships exactly these files, each pinned to its sha256, and the frontend check expects them served.'),
  content_types: (value, at) => contentTypesRows(at, value),
  props: (value, at) => propsRows(at, value),
  extra_files: (value, at) => extraFilesRows(at, value, 'with the bundle'),
};

export const HTTP_CHECK_SPEC: Spec = {
  path: textField('Path'),
  status: (value, at) => [row(at, 'Status', rawText(value, at))],
  contains: textField('Body contains'),
};

export const CHECKS_SPEC: Spec = {
  smoke_test: (value, at) => smokeRows(at, value),
  health: (value, at) => [row(at, 'Health check', pythonTruthy(value) ? 'yes' : 'no')],
  http: (value, at) => listOf(at, value, (item, here) => prefixed('GET', accountFor(item, HTTP_CHECK_SPEC, here))),
};

function memberSpec(ctx: BatonViewContext): Spec {
  return {
    role: textField('Role (as the proposer named it)'),
    canister_id: canisterRows(ctx),
    kind: textField('Kind'),
    expected_module_hash: hashRow('Module hash now', 'Pre-flight refuses the release unless the member runs this module.'),
    wasm: (value, at) => wasmRefRows(ctx, at, value, 'Release wasm'),
    bundle: (value, at) => value === null ? [row(at, 'Bundle', 'unchanged')] : prefixed('Bundle', accountFor(value, BUNDLE_SPEC, at)),
    checks: (value, at) => value === null ? [row(at, 'Checks', 'module hash only')] : prefixed('Check', accountFor(value, CHECKS_SPEC, at)),
  };
}

function memberRows(ctx: BatonViewContext, item: unknown, at: Walk): ApprovalRow[] {
  const rows = accountFor(item, memberSpec(ctx), at);
  const m = asRecord(item);
  const cid = typeof m?.canister_id === 'string' ? m.canister_id.trim() : '';
  const c = cid ? known(ctx, cid) : undefined;
  if (m && c) {
    const role = typeof m.role === 'string' ? m.role.trim() : '';
    if (role && role !== roleOf(c)) {
      rows.unshift(warn(child(at, 'role'), 'Role', `${role} — Casals knows ${cid} as ${roleOf(c)} (${c.name})`,
        `The member called ${role} is the canister Casals records as ${c.name}: the Baton installs on the canister id, whatever the role says.`));
    }
    if (typeof m.kind === 'string' && c.kind && m.kind !== c.kind) {
      rows.unshift(warn(child(at, 'kind'), 'Kind', `${m.kind} — Casals records ${c.name} as a ${c.kind}`, `${c.name} is a ${c.kind} in Casals' records.`));
    }
  }
  return rows;
}

function maintenanceSpec(ctx: BatonViewContext): Spec {
  return {
    wasm: (value, at) => {
      const rows = wasmRefRows(ctx, at, value, 'Maintenance wasm');
      const key = asRecord(value)?.key;
      if (typeof key === 'string' && key.trim() && key.trim() !== CASALS_MAINTENANCE_WASM) {
        rows.unshift(warn(at, 'Maintenance wasm', key, `Every frontend runs ${key} during the window, not ${CASALS_MAINTENANCE_WASM}.`));
      }
      return rows;
    },
    message: textField('Maintenance message'),
    title: textField('Maintenance title'),
    duration_seconds: (value, at) => [row(at, 'Announced duration', `${rawText(value, at)} s`)],
    copy_paths: {
      show: (value, at) => {
        if (value === null) return [row(at, 'Files kept through the window', BATON_DEFAULT_COPY_PATHS.join('\n'))];
        if (!Array.isArray(value)) return [rawRow(at, value, 'copy_paths should be a list')];
        return [row(at, 'Files kept through the window', value.map((p) => shownText(String(p))).join('\n') || '(none)',
          { note: 'The Baton copies these files from each frontend into its maintenance page.' })];
      },
      absent: (at) => [row(at, 'Files kept through the window', `${BATON_DEFAULT_COPY_PATHS.join('\n')}\n(the Baton's default)`)],
    },
  };
}

export function releasePayloadSpec(ctx: BatonViewContext): Spec {
  return {
    release: (value, at) => accountFor(value, RELEASE_INFO_SPEC, at),
    members: (value, at) => listOf(at, value, (item, here) => memberRows(ctx, item, here)),
    maintenance: (value, at) => value === null ? [row(at, 'Maintenance page', 'none')] : accountFor(value, maintenanceSpec(ctx), at),
    not_before: {
      show: (value, at) => value === null ? [row(at, 'Starts', 'as soon as it is approved')]
        : [row(at, 'Starts no earlier than', nsWithDigits(value, at), { note: 'Once approved, the Baton waits until then.' })],
      absent: (at) => [row(at, 'Starts', 'as soon as it is approved')],
    },
    bake_window_seconds: bakeWindowField(ctx),
    approval_policy: approvalPolicyField(),
    snapshots_keep: snapshotsKeepField(ctx),
  };
}

// ── snapshot_restore ─────────────────────────────────────────────────────────

function restoreTargetSpec(ctx: BatonViewContext): Spec {
  return {
    canister_id: canisterRows(ctx),
    snapshot_id: textField('Loads snapshot'),
  };
}

function restoreTargetRows(ctx: BatonViewContext, item: unknown, at: Walk): ApprovalRow[] {
  const rows = accountFor(item, restoreTargetSpec(ctx), at);
  const t = asRecord(item);
  const cid = typeof t?.canister_id === 'string' ? t.canister_id.trim() : '';
  const sid = typeof t?.snapshot_id === 'string' ? t.snapshot_id.trim() : '';
  if (cid && sid) {
    const list = ctx.snapshots?.[cid];
    const snap = list?.find((s) => s.id === sid);
    if (snap) {
      const bits = [snap.taken_at ? `taken ${nsText(snap.taken_at)}` : '', snap.size ? `${snap.size.toLocaleString('en-US')} bytes` : '', snap.label ? `by: ${snap.label}` : ''].filter(Boolean);
      rows.push(row(child(at, 'snapshot_id'), 'Snapshot', bits.join(' · ') || 'no details', { note: 'Its code and data replace the canister\'s: every change since then is gone.' }));
    } else {
      rows.push(warn(child(at, 'snapshot_id'), 'Snapshot', list ? 'not among the canister\'s snapshots' : 'details could not be read',
        `The details of snapshot ${sid} on ${cid} are not available here: check when it was taken before approving.`));
    }
  }
  return rows;
}

export function restorePayloadSpec(ctx: BatonViewContext): Spec {
  return {
    targets: (value, at) => listOf(at, value, (item, here) => restoreTargetRows(ctx, item, here)),
    label: textField('Label'),
    snapshots_keep: snapshotsKeepField(ctx),
    approval_policy: approvalPolicyField(),
  };
}

// ── controller_grant ─────────────────────────────────────────────────────────

export function grantPayloadSpec(ctx: BatonViewContext): Spec {
  return {
    principal: (value, at) => {
      if (typeof value !== 'string') return [rawRow(at, value, 'the principal should be text')];
      const c = known(ctx, value.trim());
      return [warn(at, 'Principal', c ? canisterName(ctx, value.trim()) : shownText(value),
        'This principal becomes (or stops being) an Internet Computer controller of every canister below: full control of its code, data and cycles.')];
    },
    targets: (value, at) => {
      if (!Array.isArray(value)) return [rawRow(at, value, 'targets should be a list of canister ids')];
      const text = value.map((cid) => (typeof cid === 'string' ? canisterName(ctx, cid.trim()) : rawText(cid))).join('\n') || '(none)';
      if (!ctx.canisters) at.warnings.push(NOT_COMPARED_CANISTERS);
      const strangers = ctx.canisters ? value.filter((cid) => typeof cid === 'string' && cid.trim() && !known(ctx, cid.trim())).map((cid) => String(cid).trim()) : [];
      return strangers.length
        ? [warn(at, 'Canisters', text, `${strangers.join(', ')} ${strangers.length === 1 ? 'is not a canister' : 'are not canisters'} Casals knows.`, { long: value.length > 3 })]
        : [row(at, 'Canisters', text, { long: value.length > 3 })];
    },
    revoke: {
      show: (value, at) => [row(at, 'Grant or revoke', value === true ? 'revoke' : value === false ? 'grant' : `${pythonTruthy(value) ? 'revoke' : 'grant'} (stored as ${rawText(value, at)})`)],
      absent: (at) => [row(at, 'Grant or revoke', 'grant')],
    },
    expires_at: {
      show: (value, at) => value === null ? [warn(at, 'Expires', 'never', 'The grant has no expiry: the principal stays a controller until a revoke.')]
        : [row(at, 'Expires', nsWithDigits(value, at), { note: 'The Baton removes the controller again then.' })],
      absent: (at) => [warn(at, 'Expires', 'never', 'The grant has no expiry: the principal stays a controller until a revoke.')],
    },
    reason: textField('Reason'),
    approval_policy: approvalPolicyField(),
  };
}

// ── the views ────────────────────────────────────────────────────────────────

function targetCount(payload: Record<string, unknown> | null, key = 'targets'): { ids: string[]; dupes: string[] } {
  const list = Array.isArray(payload?.[key]) ? (payload![key] as unknown[]) : [];
  const ids = list.map((t) => (typeof t === 'string' ? t : typeof asRecord(t)?.canister_id === 'string' ? String(asRecord(t)!.canister_id) : '').trim()).filter(Boolean);
  const seen = new Set<string>();
  const dupes = ids.filter((id) => (seen.has(id) ? true : (seen.add(id), false)));
  return { ids: [...new Set(ids)], dupes: [...new Set(dupes)] };
}

function blocksFor(payload: unknown, listKey: string, titleOf: (item: Record<string, unknown> | null, i: number) => string,
  rowsOf: (item: unknown, at: Walk) => ApprovalRow[], spec: Spec, at: Walk, firstTitle: string): ApprovalBlock[] {
  const rec = asRecord(payload);
  if (!rec) return [{ title: firstTitle, rows: [rawRow(at, payload, 'the payload should be an object')] }];
  const list = rec[listKey];
  const blocks: ApprovalBlock[] = [];
  const general = accountFor(rec, spec, at, [listKey]);
  if (general.length) blocks.push({ title: firstTitle, rows: general });
  const listAt = child(at, listKey);
  if (!Object.prototype.hasOwnProperty.call(rec, listKey)) {
    blocks.push({ title: listKey, rows: [rawRow(listAt, undefined, `the payload has no ${listKey}`)] });
  } else if (!Array.isArray(list)) {
    blocks.push({ title: listKey, rows: [rawRow(listAt, list, `${listKey} should be a list`)] });
  } else {
    list.forEach((item, i) => {
      const r = asRecord(item);
      const cid = typeof r?.canister_id === 'string' ? r.canister_id.trim() : undefined;
      blocks.push({ title: titleOf(r, i), canisterId: cid, rows: rowsOf(item, child(listAt, i, list)) });
    });
  }
  return blocks;
}

function affectedRow(ctx: BatonViewContext, action: BatonActionRecord, at: Walk): ApprovalRow[] {
  if (!Array.isArray(action.affected_canisters)) return [];
  return [row({ ...at, path: 'affected_canisters' }, 'Canisters the Baton stops, snapshots or changes',
    action.affected_canisters.map((cid) => canisterName(ctx, String(cid))).join('\n') || '(none)')];
}

const BLURBS: Record<string, string> = {
  [ACTION_MANAGED_UPGRADE]: 'Install sha256-pinned wasms from the store onto canisters this Baton controls, with the arguments and checks below, after the stand approves.',
  [ACTION_ASSET_PROVISION]: 'Write store bundles, and the extra files below, onto asset canisters this Baton controls, after the stand approves.',
  [ACTION_RELEASE]: 'Move every member of the stand to one release, or none: frontends show the maintenance page while the backends change, and any failed step rolls the whole stand back to its snapshots.',
  [ACTION_SNAPSHOT_RESTORE]: 'Stop each canister below, snapshot it, load the chosen snapshot (code and data) and start it again: every change since that snapshot is discarded.',
  [ACTION_CONTROLLER_GRANT]: 'Change who controls the canisters below on the Internet Computer. A controller can replace a canister\'s code and data, and take its cycles.',
};

/** The approval view of a Baton action: summary, blurb, warnings and every field of its payload. */
export function batonActionView(action: BatonActionRecord, ctx: BatonViewContext = {}): ApprovalView {
  const kind = batonKindOf(action);
  const at = startWalk();
  const payload = action.payload;
  const rec = asRecord(payload);
  const extra: string[] = [];
  let blocks: ApprovalBlock[];
  let summary: string;

  if (kind === ACTION_MANAGED_UPGRADE || kind === ACTION_ASSET_PROVISION) {
    const asset = kind === ACTION_ASSET_PROVISION;
    const spec = asset ? assetPayloadSpec(ctx) : upgradePayloadSpec(ctx);
    blocks = blocksFor(payload, 'targets', (t, i) => `Target ${i + 1}${t && typeof t.canister_id === 'string' && known(ctx, t.canister_id.trim()) ? ` · ${known(ctx, t.canister_id.trim())!.name}` : ''}`,
      (item, here) => (asset ? accountFor(item, assetTargetSpec(ctx), here) : upgradeTargetRows(ctx, item, here)), spec, at, 'Proposal');
    const { ids, dupes } = targetCount(rec);
    if (dupes.length) extra.push(`Listed more than once: ${dupes.join(', ')}. The Baton acts on each entry.`);
    const one = ids.length === 1 ? (known(ctx, ids[0])?.name ?? ids[0]) : '';
    const first = asRecord(Array.isArray(rec?.targets) ? (rec!.targets as unknown[])[0] : null);
    if (asset) {
      summary = ids.length === 1 ? `Deploy ${String(first?.bundle_namespace ?? '').trim() || 'a bundle'} to ${one}` : `Deploy bundles to ${ids.length} canisters`;
    } else {
      const file = String(first?.registry_path ?? '').split('/').pop() ?? '';
      summary = ids.length === 1 ? `Upgrade ${one}${file ? ` to ${file}` : ''}` : `Upgrade ${ids.length} canisters`;
    }
  } else if (kind === ACTION_RELEASE) {
    blocks = blocksFor(payload, 'members', (m, i) => {
      const role = typeof m?.role === 'string' ? m.role.trim() : '';
      const cid = typeof m?.canister_id === 'string' ? m.canister_id.trim() : '';
      return `${role || `Member ${i + 1}`}${cid ? ` · ${known(ctx, cid)?.name ?? cid}` : ''}`;
    }, (item, here) => memberRows(ctx, item, here), releasePayloadSpec(ctx), at, 'Release');
    const label = typeof asRecord(rec?.release)?.label === 'string' ? String(asRecord(rec!.release)!.label).trim() : '';
    summary = label ? `Release ${label}` : 'Stand release';
  } else if (kind === ACTION_SNAPSHOT_RESTORE) {
    blocks = blocksFor(payload, 'targets', (t, i) => `Target ${i + 1}${t && typeof t.canister_id === 'string' && known(ctx, t.canister_id.trim()) ? ` · ${known(ctx, t.canister_id.trim())!.name}` : ''}`,
      (item, here) => restoreTargetRows(ctx, item, here), restorePayloadSpec(ctx), at, 'Restore');
    const { ids } = targetCount(rec);
    const first = asRecord(Array.isArray(rec?.targets) ? (rec!.targets as unknown[])[0] : null);
    const sid = String(first?.snapshot_id ?? '').trim();
    summary = ids.length === 1
      ? `Restore ${known(ctx, ids[0])?.name ?? ids[0]} from snapshot ${sid.slice(0, 12)}${sid.length > 12 ? '…' : ''}`
      : `Restore ${ids.length} canisters from snapshots`;
  } else if (kind === ACTION_CONTROLLER_GRANT) {
    blocks = [{ title: 'Controller grant', rows: accountFor(payload, grantPayloadSpec(ctx), at) }];
    const principal = String(rec?.principal ?? '').trim() || '(no principal)';
    const n = Array.isArray(rec?.targets) ? (rec!.targets as unknown[]).length : 0;
    summary = rec?.revoke === true
      ? `Remove ${principal} as controller of ${n} canister${n === 1 ? '' : 's'}`
      : `Make ${principal} a controller of ${n} canister${n === 1 ? '' : 's'}`;
  } else {
    blocks = [{ title: 'Payload', rows: [rawRow(at, payload, `this page does not know the action type ${kind}`)] }];
    summary = kind.replace(/_/g, ' ');
    extra.push(`This page does not know the action type ${kind}: its whole payload is shown as sent.`);
  }

  if (action.summary_cut === true) {
    extra.unshift('This is a shortened summary of the action, not the action itself: open it in full (get_action) before judging it.');
  }
  const affected = affectedRow(ctx, action, at);
  if (affected.length && blocks.length) blocks[0] = { ...blocks[0], rows: [...blocks[0].rows, ...affected] };
  return finishView(kind, summary, BLURBS[kind] ?? '', blocks, at, extra);
}

/** The fields each level of each payload shows: what batonActionViews.test.ts compares with the Baton's code. */
export function batonSpecLevels(): Record<string, string[]> {
  const ctx: BatonViewContext = {};
  const keys = (spec: Spec) => Object.keys(spec);
  return {
    'managed_upgrade.payload': keys(upgradePayloadSpec(ctx)),
    'managed_upgrade.target': keys(upgradeTargetSpec(ctx)),
    smoke_test: keys(SMOKE_TEST_SPEC),
    approval_policy: keys(APPROVAL_POLICY_SPEC),
    'managed_asset_provision.payload': keys(assetPayloadSpec(ctx)),
    'managed_asset_provision.target': keys(assetTargetSpec(ctx)),
    extra_file: keys(EXTRA_FILE_SPEC),
    'stand_release.payload': keys(releasePayloadSpec(ctx)),
    'stand_release.release': keys(RELEASE_INFO_SPEC),
    'stand_release.member': keys(memberSpec(ctx)),
    wasm_ref: keys(WASM_REF_SPEC),
    bundle: keys(BUNDLE_SPEC),
    props_entry: keys(PROPS_ENTRY_SPEC),
    checks: keys(CHECKS_SPEC),
    http_check: keys(HTTP_CHECK_SPEC),
    maintenance: keys(maintenanceSpec(ctx)),
    'snapshot_restore.payload': keys(restorePayloadSpec(ctx)),
    'snapshot_restore.target': keys(restoreTargetSpec(ctx)),
    'controller_grant.payload': keys(grantPayloadSpec(ctx)),
  };
}
