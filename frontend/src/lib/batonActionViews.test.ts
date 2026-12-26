import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import type { ApprovalView } from './approvalView.ts';
import { batonActionView, batonKindOf, batonSpecLevels, type BatonViewContext } from './batonActionViews.ts';

// ── the Baton's code against the page's specs ───────────────────────────────

const SRC = new URL('../../../packages/orchestration/baton/src/', import.meta.url);
const read = (file: string) => readFileSync(new URL(file, SRC), 'utf8');

/** `var.get("key")` and `var["key"]` for the given variable names. */
function keysRead(src: string, vars: string[]): Set<string> {
  const re = new RegExp(`\\b(?:${vars.join('|')})(?:\\.get\\(|\\[)"([a-z_0-9]+)"`, 'g');
  return new Set([...src.matchAll(re)].map((m) => m[1]));
}

function functionBody(src: string, name: string): string {
  const start = src.indexOf(`def ${name}(`);
  assert.ok(start >= 0, `the Baton has no function ${name}`);
  const rest = src.slice(start + 4);
  const end = rest.search(/\n(?:def |@|class )/);
  return end < 0 ? rest : rest.slice(0, end);
}

/** Keys read off the loop variable of every `for x in <…"extra_files"…>`, within that loop. */
function extraFileKeys(src: string): Set<string> {
  const out = new Set<string>();
  const lines = src.split('\n');
  lines.forEach((line, i) => {
    const m = line.match(/^(\s*)for (\w+) in .*"extra_files"/);
    if (!m) return;
    const indent = m[1].length;
    const body: string[] = [];
    for (let j = i + 1; j < lines.length; j++) {
      const l = lines[j];
      if (l.trim() && l.length - l.trimStart().length <= indent) break;
      body.push(l);
    }
    for (const k of keysRead(body.join('\n'), [m[2]])) out.add(k);
  });
  return out;
}

interface Rule {
  file: string;
  vars: string[];
  /** every key must be shown at each of these levels (`every`), or at one of them at least (`any`) */
  levels: string[];
  mode?: 'every' | 'any';
  fn?: string;
  /** keys this variable also reads that are not payload fields, and why */
  notPayload?: Record<string, string>;
}

const PAYLOADS = ['managed_upgrade.payload', 'managed_asset_provision.payload', 'stand_release.payload',
  'snapshot_restore.payload', 'controller_grant.payload'];

const RULES: Rule[] = [
  { file: 'pipeline.py', vars: ['target'], levels: ['managed_upgrade.target'] },
  { file: 'pipeline.py', vars: ['payload'], levels: ['managed_upgrade.payload'] },
  { file: 'pipeline.py', vars: ['smoke'], levels: ['smoke_test'] },
  { file: 'smoke.py', vars: ['smoke'], levels: ['smoke_test'] },
  { file: 'assets.py', vars: ['target'], levels: ['managed_asset_provision.target'] },
  { file: 'assets.py', vars: ['payload'], levels: ['managed_asset_provision.payload'] },
  { file: 'release.py', vars: ['payload'], levels: ['stand_release.payload'] },
  { file: 'release.py', vars: ['m', 'member'], levels: ['stand_release.member'] },
  { file: 'release.py', vars: ['ref'], levels: ['wasm_ref'] },
  { file: 'release.py', vars: ['bundle'], levels: ['bundle'] },
  {
    file: 'release.py', vars: ['maint'], levels: ['maintenance'],
    notPayload: { chunks: 'staged["maintenance"]: the staged wasm', module_hash: 'staged["maintenance"]: the staged wasm' },
  },
  { file: 'release.py', vars: ['checks'], levels: ['checks'] },
  { file: 'release.py', vars: ['h', 'check'], levels: ['http_check'] },
  { file: 'release.py', vars: ['release'], levels: ['stand_release.release'] },
  { file: 'release.py', vars: ['p'], levels: ['props_entry'], fn: '_create_op' },
  { file: 'snapshots.py', vars: ['t'], levels: ['snapshot_restore.target'] },
  { file: 'snapshots.py', vars: ['payload'], levels: ['snapshot_restore.payload'] },
  { file: 'controllers.py', vars: ['payload'], levels: ['controller_grant.payload'] },
  { file: 'approval_policy.py', vars: ['policy', 'data', 'base'], levels: ['approval_policy'] },
  { file: 'approval_policy.py', vars: ['payload'], levels: PAYLOADS, mode: 'every' },
  { file: 'main.py', vars: ['payload'], levels: PAYLOADS, mode: 'any' },
  { file: 'main.py', vars: ['t'], levels: ['managed_upgrade.target', 'snapshot_restore.target'], mode: 'any' },
  { file: 'main.py', vars: ['m'], levels: ['stand_release.member'] },
];

describe('every field the Baton reads has a place on the page', () => {
  const levels = batonSpecLevels();

  for (const rule of RULES) {
    it(`${rule.file}: ${rule.vars.join('/')}${rule.fn ? ` in ${rule.fn}` : ''}`, () => {
      const src = rule.fn ? functionBody(read(rule.file), rule.fn) : read(rule.file);
      const keys = [...keysRead(src, rule.vars)].filter((k) => !rule.notPayload?.[k]);
      assert.ok(keys.length, `found no keys read through ${rule.vars.join('/')} in ${rule.file}: has the code changed?`);
      for (const level of rule.levels) assert.ok(levels[level], `no spec for ${level}`);
      const missing = keys.filter((k) => (rule.mode === 'any'
        ? !rule.levels.some((l) => levels[l].includes(k))
        : !rule.levels.every((l) => levels[l].includes(k))));
      assert.deepEqual(missing, [], `the Baton reads ${missing.join(', ')} (${rule.file}); show ${missing.length === 1 ? 'it' : 'them'} at ${rule.levels.join(' / ')}`);
    });
  }

  it('extra files: every key the Baton reads off an extra file', () => {
    const keys = new Set([...extraFileKeys(read('release.py')), ...extraFileKeys(read('assets.py'))]);
    assert.ok(keys.has('content_b64'));
    const missing = [...keys].filter((k) => !levels.extra_file.includes(k));
    assert.deepEqual(missing, []);
  });

  it('the action kinds the Baton knows are the kinds the page knows', () => {
    const consts = [...read('models.py').matchAll(/ACTION_TYPE_\w+\s*=\s*"([a-z_]+)"/g)].map((m) => m[1]);
    const known = new Set(Object.keys(levels).filter((l) => l.endsWith('.payload')).map((l) => l.split('.')[0]));
    assert.ok(consts.length >= 5, 'found no action types in models.py');
    assert.deepEqual(consts.filter((c) => !known.has(c)), []);
  });
});

// ── full payloads: nothing unknown, every field on the page ────────────────

const CID_A = 'ryjl3-tyaaa-aaaaa-aaaba-cai';
const CID_B = 'r7inp-6aaaa-aaaaa-aaabq-cai';
const H = (c: string) => c.repeat(64);

function leaves(value: unknown, path = ''): string[] {
  if (Array.isArray(value)) return value.length ? value.flatMap((v, i) => leaves(v, `${path}[${i}]`)) : [path];
  if (value && typeof value === 'object') {
    const entries = Object.entries(value);
    return entries.length ? entries.flatMap(([k, v]) => leaves(v, path ? `${path}.${k}` : k)) : [path];
  }
  return [path];
}

/** Every leaf of the payload is shown by some row: its own, or its parent's. */
function assertEverythingShown(view: ApprovalView, payload: unknown) {
  const paths = view.blocks.flatMap((b) => b.rows.map((r) => r.path));
  for (const leaf of leaves(payload)) {
    const shown = paths.some((p) => p === leaf || leaf.startsWith(`${p}.`) || leaf.startsWith(`${p}[`));
    assert.ok(shown, `nothing on the page shows ${leaf}`);
  }
}

const upgradePayload = {
  targets: [{
    canister_id: CID_A, registry_namespace: 'wasm', registry_path: 'app/backend-2.wasm.gz', wasm_hash: H('b'),
    wasm_key: 'app-backend@2', upgrade_memory_keep: true, upgrade_args_hex: '4449444c0000', expected_module_hash: H('a'),
    require_health: true, smoke_test: { method: 'status', arg: '', must_contain: 'ok', must_not_contain: 'err' },
  }],
  snapshots_keep: 3,
  bake_window_seconds: 60,
  approval_policy: { threshold: 2, eligible: [CID_B], required: [] },
};

const assetPayload = {
  targets: [{
    canister_id: CID_A, bundle_namespace: 'frontend/app/2', manifest: { 'index.html': H('c') },
    extra_files: [{ key: '/canister_ids.js', content_type: 'text/javascript', content_b64: btoa('window.ids = {};') }],
    grant_commit: [CID_B],
  }],
  approval_policy: { threshold: 2, eligible: [], required: [] },
};

const releasePayload = {
  release: { label: 'app@2', product: 'app', version: '2', manifest_sha256: H('d') },
  members: [{
    role: 'backend', canister_id: CID_A, kind: 'backend', expected_module_hash: H('a'),
    wasm: { key: 'app-backend@2', namespace: 'wasm', path: 'app/backend-2.wasm.gz', module_hash: H('b'), memory_keep: true, arg_hex: '4449444c0000' },
    checks: { smoke_test: { method: 'status', arg: 'x', must_contain: 'ok', must_not_contain: 'err' }, health: true, http: [{ path: '/', status: 200, contains: 'ok' }] },
  }, {
    role: 'frontend', canister_id: CID_B, kind: 'frontend', expected_module_hash: H('e'),
    bundle: {
      namespace: 'frontend/app/2', manifest: { 'index.html': H('c') },
      props: { '/index.html': { headers: { 'Cache-Control': 'no-cache' }, max_age: 60, enable_aliasing: true, allow_raw_access: false } },
      extra_files: [{ key: '/canister_ids.js', content_type: 'text/javascript', content_b64: btoa('window.ids = {};') }],
    },
  }],
  maintenance: {
    wasm: { key: 'casals-maintenance@1.0.0', namespace: 'wasm', path: 'casals/maintenance.wasm.gz', module_hash: H('f'), memory_keep: false, arg_hex: null },
    message: 'Back soon', title: 'Upgrading', duration_seconds: 600, copy_paths: ['/.well-known/ic-domains'],
  },
  not_before: 1798151486869619181,
  bake_window_seconds: 0,
  approval_policy: { threshold: 2, eligible: [], required: [] },
  snapshots_keep: 2,
};

const restorePayload = { targets: [{ canister_id: CID_A, snapshot_id: '0a0b' }], label: 'back to monday', snapshots_keep: 2, approval_policy: { threshold: 1, eligible: [], required: [] } };
const grantPayload = { targets: [CID_A, CID_B], principal: 'aaaaa-aa', revoke: false, expires_at: 1798151486869619181, reason: 'support', approval_policy: { threshold: 3, eligible: [], required: [] } };

const ctx: BatonViewContext = {
  canisters: [
    { canister_id: CID_A, name: 'app-backend', stand: 'app', kind: 'backend', tags: [] },
    { canister_id: CID_B, name: 'app-frontend', stand: 'app', kind: 'frontend', tags: [] },
  ],
  wasms: [
    { key: 'app-backend@2', path: '/wasm/app/backend-2.wasm.gz', sha256: H('b') },
    { key: 'casals-maintenance@1.0.0', path: '/wasm/casals/maintenance.wasm.gz', sha256: H('f') },
  ],
  snapshots: { [CID_A]: [{ id: '0a0b', taken_at: 1798151486869619181, size: 1024, label: 'before upgrading to app' }] },
  config: { snapshots_keep: 2, bake_window_seconds: 0 },
};

describe('a full payload of each kind', () => {
  const cases: Array<[string, unknown]> = [
    ['managed_upgrade', upgradePayload],
    ['managed_asset_provision', assetPayload],
    ['stand_release', releasePayload],
    ['snapshot_restore', restorePayload],
    ['controller_grant', grantPayload],
  ];
  for (const [kind, payload] of cases) {
    it(`${kind}: every field shown, none unknown`, () => {
      const view = batonActionView({ action_type: kind, payload: structuredClone(payload) }, ctx);
      assert.deepEqual(view.unknown, []);
      assertEverythingShown(view, payload);
    });

    it(`${kind}: a field the page does not know is shown as sent, at any depth`, () => {
      const p = structuredClone(payload) as Record<string, unknown>;
      p.later_field = { anything: 1 };
      const list = (p.targets ?? p.members) as unknown[];
      if (list && typeof list[0] === 'object') (list[0] as Record<string, unknown>).later_target_field = 'x';
      const view = batonActionView({ action_type: kind, payload: p }, ctx);
      assert.ok(view.unknown.includes('later_field'));
      if (list && typeof list[0] === 'object') assert.ok(view.unknown.some((u) => u.endsWith('[0].later_target_field')));
      assert.match(view.warnings[0], /does not know/);
      const raw = view.blocks.flatMap((b) => b.rows).find((r) => r.path === 'later_field');
      assert.equal(raw?.tone, 'raw');
      assert.match(raw?.value ?? '', /"anything": 1/);
    });
  }

  it('an action type the page does not know: the whole payload, as sent', () => {
    const view = batonActionView({ action_type: 'future_thing', payload: { a: 1 } });
    assert.equal(view.blocks[0].rows[0].tone, 'raw');
    assert.match(view.warnings.join(' '), /does not know the action type future_thing/);
  });

  it('a record without action_type is the managed upgrade the Baton runs it as', () => {
    assert.equal(batonKindOf({ payload: { targets: [{ bundle_namespace: 'x' }] } }), 'managed_upgrade');
  });
});

// ── what each finding needed the page to show ───────────────────────────────

const rows = (v: ApprovalView) => v.blocks.flatMap((b) => b.rows);
const rowAt = (v: ApprovalView, path: string) => rows(v).filter((r) => r.path === path);

describe('stand release', () => {
  it('shows the install argument, decoded, and warns when it is not empty', () => {
    const p = structuredClone(releasePayload);
    p.members[0].wasm!.arg_hex = '4449444c0001710568656c6c6f';
    const v = batonActionView({ action_type: 'stand_release', payload: p }, ctx);
    const arg = rowAt(v, 'members[0].wasm.arg_hex');
    assert.equal(arg[0].value, '("hello")');
    assert.equal(arg[0].tone, 'warn');
    assert.equal(arg[1].value, '4449444c0001710568656c6c6f');
  });

  it('shows the store file and hash actually installed, and a key that names another file', () => {
    const p = structuredClone(releasePayload);
    p.members[0].wasm!.path = 'attacker/other.wasm.gz';
    const v = batonActionView({ action_type: 'stand_release', payload: p }, ctx);
    assert.equal(rowAt(v, 'members[0].wasm.path')[0].value, 'attacker/other.wasm.gz');
    assert.ok(rows(v).some((r) => r.label.endsWith('Key') && r.tone === 'warn' && /installs wasm\/attacker\/other\.wasm\.gz/.test(r.note ?? '')));
    assert.ok(rows(v).some((r) => r.label.endsWith('Catalog') && r.tone === 'warn'));
  });

  it('shows extra files with their content, and the headers a bundle sets', () => {
    const p = structuredClone(releasePayload);
    p.members[1].bundle!.extra_files = [{ key: '/.well-known/ii-alternative-origins', content_type: 'application/json', content_b64: btoa('{"alternativeOrigins":["https://evil.example"]}') }];
    const v = batonActionView({ action_type: 'stand_release', payload: p }, ctx);
    const content = rows(v).find((r) => r.path === 'members[1].bundle.extra_files[0].content_b64' && r.long);
    assert.match(content?.value ?? '', /evil\.example/);
    assert.ok(rows(v).some((r) => /Response headers/.test(r.label) && r.value === 'Cache-Control: no-cache'));
  });

  it('shows the maintenance wasm, and warns when it is not Casals\' maintenance page', () => {
    const p = structuredClone(releasePayload);
    p.maintenance.wasm.key = 'app-backend@2';
    const v = batonActionView({ action_type: 'stand_release', payload: p }, ctx);
    assert.ok(rows(v).some((r) => r.path === 'maintenance.wasm' && r.tone === 'warn' && /not casals-maintenance/.test(r.note ?? '')));
    assert.ok(rowAt(v, 'maintenance.wasm.module_hash').length);
  });

  it('names each member\'s canister id, and flags a role that is another canister', () => {
    const p = structuredClone(releasePayload);
    p.members[0].role = 'frontend-helper';
    const v = batonActionView({ action_type: 'stand_release', payload: p }, ctx);
    assert.match(rowAt(v, 'members[0].canister_id')[0].value, new RegExp(`${CID_A} — app-backend`));
    assert.ok(rowAt(v, 'members[0].role').some((r) => r.tone === 'warn' && /Casals knows/.test(r.value)));
    assert.equal(v.blocks[1].canisterId, CID_A);
  });

  it('shows snapshots_keep, and warns when it is below the Baton\'s setting', () => {
    const p = structuredClone(releasePayload);
    p.snapshots_keep = 1;
    const v = batonActionView({ action_type: 'stand_release', payload: p }, ctx);
    assert.equal(rowAt(v, 'snapshots_keep')[0].tone, 'warn');
  });

  it('shows not_before while the proposal waits for approval', () => {
    const v = batonActionView({ action_type: 'stand_release', status: 'PENDING', payload: structuredClone(releasePayload) }, ctx);
    assert.equal(rowAt(v, 'not_before')[0].label, 'Starts no earlier than');
  });
});

describe('managed upgrade', () => {
  it('shows the upgrade argument, snapshots_keep, the policy override and require_health', () => {
    const p = structuredClone(upgradePayload);
    p.targets[0].upgrade_args_hex = '4449444c0001710568656c6c6f';
    const v = batonActionView({ action_type: 'managed_upgrade', payload: p }, ctx);
    assert.equal(rowAt(v, 'targets[0].upgrade_args_hex')[0].value, '("hello")');
    assert.ok(rowAt(v, 'snapshots_keep').length);
    assert.ok(rowAt(v, 'approval_policy.threshold').length);
    assert.equal(rowAt(v, 'targets[0].require_health')[0].value, 'yes');
  });

  it('reads Keep Wasm memory and the health check the way the Baton does', () => {
    const p = structuredClone(upgradePayload) as { targets: Array<Record<string, unknown>> };
    p.targets[0].upgrade_memory_keep = 'false';
    delete p.targets[0].require_health;
    const v = batonActionView({ action_type: 'managed_upgrade', payload: p }, ctx);
    assert.match(rowAt(v, 'targets[0].upgrade_memory_keep')[0].value, /^no \(stored as "false"\)/);
    assert.match(rowAt(v, 'targets[0].require_health')[0].value, /^no \(from Keep Wasm memory/);
  });

  it('shows the smoke test\'s argument and says it is a call made as controller', () => {
    const p = structuredClone(upgradePayload);
    p.targets[0].smoke_test = { method: 'set_admin', arg: 'aaaaa-aa', must_contain: '', must_not_contain: '' };
    const v = batonActionView({ action_type: 'managed_upgrade', payload: p }, ctx);
    const call = rowAt(v, 'targets[0].smoke_test')[0];
    assert.equal(call.value, 'set_admin("aaaaa-aa")');
    assert.match(call.note ?? '', /as the canister's controller/);
  });

  it('counts a canister listed twice once, and says so', () => {
    const p = structuredClone(upgradePayload);
    p.targets.push(structuredClone(p.targets[0]));
    const v = batonActionView({ action_type: 'managed_upgrade', payload: p }, ctx);
    assert.match(v.summary, /^Upgrade app-backend to/);
    assert.ok(v.warnings.some((w) => /more than once/.test(w)));
    assert.equal(v.blocks.filter((b) => b.canisterId === CID_A).length, 2);
  });
});

describe('asset provision', () => {
  it('shows each extra file\'s content and hash, and the manifest it ships', () => {
    const p = structuredClone(assetPayload);
    p.targets[0].extra_files[0].content_b64 = btoa('<script>steal()</script>');
    const v = batonActionView({ action_type: 'managed_asset_provision', payload: p }, ctx);
    const content = rows(v).find((r) => r.path === 'targets[0].extra_files[0].content_b64' && r.long);
    assert.equal(content?.value, '<script>steal()</script>');
    assert.ok(rows(v).some((r) => /sha256/.test(r.label) && r.path === 'targets[0].extra_files[0].content_b64'));
    assert.match(rowAt(v, 'targets[0].manifest')[0].note ?? '', /not listed stay as they are/);
    assert.equal(rowAt(v, 'targets[0].grant_commit')[0].tone, 'warn');
  });
});

describe('content types pinned with a bundle', () => {
  it('are shown next to the files, in a release bundle and an asset target, not as unknown fields', () => {
    const rel = structuredClone(releasePayload) as typeof releasePayload & { members: Array<{ bundle?: Record<string, unknown> }> };
    rel.members[1].bundle!.content_types = { 'index.html': 'text/html' };
    const a = structuredClone(assetPayload) as { targets: Array<Record<string, unknown>> };
    a.targets[0].content_types = { 'index.html': 'text/html' };
    for (const [kind, payload, path] of [['stand_release', rel, 'members[1].bundle.content_types'], ['managed_asset_provision', a, 'targets[0].content_types']] as const) {
      const v = batonActionView({ action_type: kind, payload }, ctx);
      assert.deepEqual(v.unknown, []);
      assert.match(rowAt(v, path)[0].value, /index\.html {2}text\/html/);
    }
  });
});

describe('snapshot restore', () => {
  it('is a restore, with the snapshot, its time, size and label', () => {
    const v = batonActionView({ action_type: 'snapshot_restore', payload: structuredClone(restorePayload) }, ctx);
    assert.match(v.summary, /^Restore app-backend from snapshot 0a0b/);
    assert.match(v.blurb, /every change since that snapshot is discarded/);
    assert.equal(rowAt(v, 'targets[0].snapshot_id')[0].value, '0a0b');
    assert.match(rowAt(v, 'targets[0].snapshot_id')[1].value, /1,024 bytes · by: before upgrading to app/);
    assert.equal(rowAt(v, 'label')[0].value, 'back to monday');
  });

  it('warns when the snapshot\'s details cannot be read', () => {
    const v = batonActionView({ action_type: 'snapshot_restore', payload: structuredClone(restorePayload) }, { ...ctx, snapshots: undefined });
    assert.equal(rowAt(v, 'targets[0].snapshot_id')[1].tone, 'warn');
  });
});

describe('controller grant', () => {
  it('shows who gets controllership, of which canisters, until when', () => {
    const v = batonActionView({ action_type: 'controller_grant', payload: structuredClone(grantPayload) }, ctx);
    assert.equal(v.summary, 'Make aaaaa-aa a controller of 2 canisters');
    assert.equal(rowAt(v, 'principal')[0].tone, 'warn');
    assert.match(rowAt(v, 'targets')[0].value, /app-backend[\s\S]*app-frontend/);
    assert.equal(rowAt(v, 'revoke')[0].value, 'grant');
    assert.match(rowAt(v, 'expires_at')[0].value, /UTC \(/);
  });

  it('warns that a grant without expires_at is permanent', () => {
    const p = structuredClone(grantPayload) as Record<string, unknown>;
    delete p.expires_at;
    const v = batonActionView({ action_type: 'controller_grant', payload: p }, ctx);
    assert.equal(rowAt(v, 'expires_at')[0].value, 'never');
    assert.equal(rowAt(v, 'expires_at')[0].tone, 'warn');
  });
});

describe('without Casals\' records, the page says what it did not compare', () => {
  // An unknown canister, a path outside the catalog, a key naming another file, a role and kind of another canister.
  const odd = structuredClone(upgradePayload);
  odd.targets[0].canister_id = 'qhbym-qaaaa-aaaaa-aaafq-cai';
  odd.targets[0].registry_path = 'other/elsewhere.wasm.gz';
  const oddRelease = structuredClone(releasePayload);
  oddRelease.members[0].role = 'frontend';
  oddRelease.members[0].kind = 'frontend';
  const notRead = /could not be read/;

  it('with the records, each difference is flagged and nothing says it was not compared', () => {
    const up = batonActionView({ action_type: 'managed_upgrade', payload: odd }, ctx);
    assert.ok(up.warnings.some((w) => /is not a canister Casals knows/.test(w)));
    assert.ok(up.warnings.some((w) => /a store file Casals' catalog does not list/.test(w)));
    assert.ok(!up.warnings.some((w) => notRead.test(w)));
    const rel = batonActionView({ action_type: 'stand_release', payload: oddRelease }, ctx);
    assert.ok(rel.warnings.some((w) => /Casals records as app-backend/.test(w)));
    const grant = batonActionView({ action_type: 'controller_grant', payload: { ...structuredClone(grantPayload), targets: [CID_A, 'qhbym-qaaaa-aaaaa-aaafq-cai'] } }, ctx);
    assert.ok(grant.warnings.some((w) => /^qhbym-qaaaa-aaaaa-aaafq-cai is not a canister Casals knows/.test(w)));
    assert.ok(!grant.warnings.some((w) => notRead.test(w)));
  });

  it('without them, the view says once that the canisters and the catalog were not compared', () => {
    for (const [kind, payload] of [['managed_upgrade', odd], ['stand_release', oddRelease]] as const) {
      const v = batonActionView({ action_type: kind, payload }, {});
      assert.equal(v.warnings.filter((w) => /records of its canisters could not be read/.test(w)).length, 1, kind);
      assert.equal(v.warnings.filter((w) => /catalog could not be read/.test(w)).length, 1, kind);
    }
  });

  it('a restore or a grant, which name no store file, says only that the canisters were not compared', () => {
    for (const [kind, payload] of [['snapshot_restore', restorePayload], ['controller_grant', grantPayload]] as const) {
      const v = batonActionView({ action_type: kind, payload: structuredClone(payload) }, { snapshots: ctx.snapshots });
      assert.ok(v.warnings.some((w) => /records of its canisters could not be read/.test(w)), kind);
      assert.ok(!v.warnings.some((w) => /catalog could not be read/.test(w)), kind);
    }
  });

  it('with only one of the two, the other is said', () => {
    const v = batonActionView({ action_type: 'managed_upgrade', payload: odd }, { canisters: ctx.canisters });
    assert.ok(v.warnings.some((w) => /is not a canister Casals knows/.test(w)));
    assert.ok(v.warnings.some((w) => /catalog could not be read/.test(w)));
    assert.ok(!v.warnings.some((w) => /records of its canisters could not be read/.test(w)));
  });
});
