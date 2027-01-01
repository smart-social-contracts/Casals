import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import { idlFactory } from './conductor.ts';
import {
  describeMonitorState,
  fetchMonitorInstanceStatus,
  fetchMonitorService,
  healthHeadline,
  howOften,
  instanceIdFromInstanceUrl,
  instanceUrlFor,
  isHostedUrlFor,
  monitorBaseFromInstanceUrl,
  normalizeMonitorBase,
  notificationEmailConfirmed,
  problemView,
  registerWithMonitor,
  requestNotificationConfirmation,
  serviceLookupNeeded,
  type HealthReply,
  type MonitorHealth,
  type MonitorInstanceStatus,
} from './hostedMonitor.ts';

const CID = 'jj2e5-iyaaa-aaaac-bffeq-cai';

describe('hosted monitor URL helpers', () => {
  it('normalises pasted bases', () => {
    assert.equal(normalizeMonitorBase(' https://service.ic-casals.tech/ '), 'https://service.ic-casals.tech');
    assert.equal(normalizeMonitorBase('https://service.ic-casals.tech/v1/'), 'https://service.ic-casals.tech');
    assert.equal(normalizeMonitorBase(`https://service.ic-casals.tech/v1/${CID}`), 'https://service.ic-casals.tech');
    assert.equal(normalizeMonitorBase(''), '');
  });

  it('splits instance urls', () => {
    const url = `https://service.ic-casals.tech/v1/${CID}/`;
    assert.equal(monitorBaseFromInstanceUrl(url), 'https://service.ic-casals.tech');
    assert.equal(instanceIdFromInstanceUrl(url), CID);
    assert.equal(monitorBaseFromInstanceUrl('https://example.org/other'), '');
    assert.equal(instanceIdFromInstanceUrl('https://service.ic-casals.tech/v1/acme-staging'), 'acme-staging');
  });

  it('builds and recognises the hosted url for this conductor', () => {
    assert.equal(instanceUrlFor('https://service.ic-casals.tech/', CID), `https://service.ic-casals.tech/v1/${CID}`);
    assert.equal(instanceUrlFor('', CID), '');
    assert.equal(isHostedUrlFor(`https://service.ic-casals.tech/v1/${CID}/`, 'https://service.ic-casals.tech', CID), true);
    assert.equal(isHostedUrlFor('https://service.ic-casals.tech/v1/acme-staging', 'https://service.ic-casals.tech', CID), false);
  });

  it('asks for a /v1/service lookup only when the base changes', () => {
    const prod = `https://service.ic-casals.tech/v1/${CID}`;
    assert.equal(serviceLookupNeeded('https://service.ic-casals.tech', prod), false);
    assert.equal(serviceLookupNeeded(' https://service.ic-casals.tech/ ', prod), false);
    assert.equal(serviceLookupNeeded(`https://service.ic-casals.tech/v1/${CID}`, prod), false);
    assert.equal(serviceLookupNeeded('https://service.ic-casals.tech', 'https://service.ic-casals.tech/v1/acme-staging'), false);
    assert.equal(serviceLookupNeeded('https://service.staging.ic-casals.tech', prod), true);
    assert.equal(serviceLookupNeeded('https://service.ic-casals.tech', ''), true);
    assert.equal(serviceLookupNeeded('https://service.ic-casals.tech', 'https://example.org/other'), true);
    assert.equal(serviceLookupNeeded('', prod), false);
    assert.equal(serviceLookupNeeded('  ', ''), false);
  });
});

describe('describeMonitorState', () => {
  const base: MonitorInstanceStatus = {
    id: CID,
    canister_id: CID,
    enabled: true,
    state: 'ok',
    consent: { ok: true, reason: '' },
    cadence: { poll_interval_secs: 300, paymaster_interval_secs: 900 },
    last_poll_ts: 0,
  };
  it('maps states to copy', () => {
    assert.equal(describeMonitorState(null), 'not registered');
    assert.equal(describeMonitorState(base), 'active');
    assert.ok(
      describeMonitorState({ ...base, state: 'revoked', consent: { ok: false, reason: 'monitor_enabled is false' } })
        .includes('monitor_enabled is false'),
    );
    assert.ok(String(describeMonitorState({ ...base, state: 'unreachable' })).includes('unreachable'));
    assert.ok(String(describeMonitorState({ ...base, enabled: false })).includes('disabled'));
    assert.equal(describeMonitorState({ ...base, state: 'stale' }), 'balances not read — top-ups paused');
    assert.equal(
      describeMonitorState({ ...base, state: 'stale', sample_age_secs: 9 * 86_400 + 5 }),
      'balances not read for 9 days — top-ups paused',
    );
    assert.equal(
      describeMonitorState({ ...base, state: 'stale', sample_age_secs: 2 * 3_600 }),
      'balances not read for 2 hours — top-ups paused',
    );
  });
});

function fakeFetch(status: number, body: unknown) {
  return async (_input: string, _init?: RequestInit) =>
    new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

describe('service + registration fetches', () => {
  it('reads /v1/service and requires a principal', async () => {
    const info = await fetchMonitorService('https://m.example/v1/', fakeFetch(200, { principal: 'ah6ac-aa' }));
    assert.equal(info.principal, 'ah6ac-aa');
    await assert.rejects(fetchMonitorService('https://m.example', fakeFetch(200, {})), /principal/);
    await assert.rejects(fetchMonitorService('https://m.example', fakeFetch(503, {})), /503/);
    await assert.rejects(fetchMonitorService('', fakeFetch(200, {})), /Enter/);
  });

  it('registers and surfaces 409 details', async () => {
    let sent: any = null;
    const fetchFn = async (input: string, init?: RequestInit) => {
      sent = { input, body: JSON.parse(String(init?.body)) };
      return new Response(JSON.stringify({ created: true }), { status: 201 });
    };
    const ok = await registerWithMonitor('https://m.example', CID, { pollIntervalSecs: 300 }, fetchFn);
    assert.deepEqual(ok, { ok: true, status: 201, created: true });
    assert.equal(sent.input, 'https://m.example/v1/instances');
    assert.deepEqual(sent.body, { canister_id: CID, poll_interval_secs: 300 });

    const conflict = await registerWithMonitor(
      'https://m.example',
      CID,
      {},
      fakeFetch(409, { detail: { error: 'conductor has not consented: monitor_enabled is false', required: { monitor_principal: 'ah6ac-aa' } } }),
    );
    assert.equal(conflict.ok, false);
    assert.equal(conflict.status, 409);
    assert.ok(String(conflict.detail).includes('monitor_enabled'));
    assert.equal(conflict.required?.monitor_principal, 'ah6ac-aa');

    const plain = await registerWithMonitor('https://m.example', CID, {}, fakeFetch(429, { detail: 'too many' }));
    assert.deepEqual(plain, { ok: false, status: 429, detail: 'too many' });
    assert.equal((await registerWithMonitor('', CID)).status, 0);
  });
});

describe('the conductor read key', () => {
  const recorder = () => {
    const seen: { input: string; headers: Record<string, string> }[] = [];
    const fetchFn = async (input: string, init?: RequestInit) => {
      seen.push({ input, headers: { ...(init?.headers as Record<string, string>) } });
      return new Response(JSON.stringify({ id: 'x', confirmed: true }), { status: 200 });
    };
    return { seen, fetchFn };
  };

  it('is sent as a bearer on the per-instance status', async () => {
    const { seen, fetchFn } = recorder();
    await fetchMonitorInstanceStatus(`https://m.example/v1/${CID}`, fetchFn, 'k3y');
    assert.equal(seen[0].input, `https://m.example/v1/${CID}/status`);
    assert.equal(seen[0].headers.authorization, 'Bearer k3y');
  });

  it('is sent on the notification email routes', async () => {
    const { seen, fetchFn } = recorder();
    await requestNotificationConfirmation('https://m.example', CID, 'a@b.org', 'prin', fetchFn, 'k3y');
    assert.equal(await notificationEmailConfirmed('https://m.example', CID, 'a@b.org', 'prin', fetchFn, 'k3y'), true);
    assert.deepEqual(seen.map((s) => s.headers.authorization), ['Bearer k3y', 'Bearer k3y']);
  });

  it('is left out when the conductor has none', async () => {
    const { seen, fetchFn } = recorder();
    await fetchMonitorInstanceStatus(`https://m.example/v1/${CID}`, fetchFn);
    assert.equal('authorization' in seen[0].headers, false);
  });
});

describe('the conductor interface', () => {
  it('has every method that the page calls', () => {
    const source = readFileSync(new URL('./api.ts', import.meta.url), 'utf8');
    const called = [...source.matchAll(/\b(?:query|queryAll|update|_call|_rest)(?:<.*?>)?\('([a-z_]+)'/g)].map((m) => m[1]);
    const known = idlFactory({ IDL: { Service: (methods: object) => methods, Func: () => null } });
    assert.ok(called.includes('monitor_key_get'));
    assert.deepEqual(called.filter((m) => !(m in known)), []);
  });
});

describe('the Health page', () => {
  const fine: MonitorHealth = {
    now: 10_000, state: 'ok', checked_at: 9_900, interval_secs: 600, stale: false, mailed_to: 1, problems: [],
    canisters: { total: 3, running: 3, stopped_from_casals: 0 }, logs: { read: 3, lost: [] }, treasury: { balance: 1, available: 1, read_at: 1 },
  };
  const says = (health: Partial<MonitorHealth> | null, over: Partial<HealthReply> = {}) => {
    const { tone, title } = healthHeadline({ url: 'u', status: 200, health: health && { ...fine, ...health }, ...over });
    return [tone, title];
  };

  it('is green only when the monitor says that all is well', () => {
    assert.deepEqual(says({}), ['good', 'No problems found']);
    assert.deepEqual(says({}, { url: '' }), ['none', 'Nobody watches this orchestra']);
    assert.deepEqual(says(null, { url: null, status: 0 }), ['bad', 'Casals itself does not answer']);
    assert.deepEqual(says(null, { url: null, status: 403 }), ['none', 'You cannot read the health of this orchestra']);
    assert.deepEqual(says(null, { status: 0 }), ['bad', 'The monitor does not answer']);
    assert.deepEqual(says(null, { status: 502 }), ['bad', 'The monitor does not answer']);
    assert.deepEqual(says(null, { status: 401 }), ['none', 'You cannot read the health of this orchestra']);
    assert.deepEqual(says(null, { status: 404 }), ['none', 'The monitor has no health report']);
    assert.deepEqual(says({ state: 'revoked' }), ['bad', 'The monitor stopped watching this orchestra']);
    assert.deepEqual(says({ checked_at: 0 }), ['none', 'The first check is still to come']);
    assert.deepEqual(says({ checked_at: 0, stale: true }), ['bad', 'The monitor has not managed one check yet']);
    assert.deepEqual(says({ canisters: { total: 3, running: 1, stopped_from_casals: 1 } }), ['warn', '1 canister did not answer the last check']);
    assert.deepEqual(says({ checked_at: 1_000, stale: true }), ['bad', 'The last check was 2 hours ago']);
  });

  it('says how often the monitor looks', () => {
    assert.deepEqual([60, 600, 3600, 7200].map(howOften), ['every minute', 'every 10 minutes', 'every hour', 'every 2 hours']);
  });

  it('counts what is broken apart from what to keep an eye on', () => {
    const [crash, low] = [{ kind: 'crash', since: 1, canister: 'a' }, { kind: 'low', since: 1, canister: 'b' }];
    assert.deepEqual(says({ problems: [crash, low] }), ['bad', '1 problem']);
    assert.deepEqual(says({ problems: [crash, crash] }), ['bad', '2 problems']);
    assert.deepEqual(says({ problems: [low] }), ['warn', '1 thing to keep an eye on']);
  });

  it('says what is wrong with which canister and where to go', () => {
    assert.deepEqual(problemView({ kind: 'crash', since: 1, canister: 'agora', count: 3, text: 'the vault is empty' }),
      { tone: 'bad', title: 'agora crashed 3 times', detail: 'the vault is empty', href: '/orchestra', page: 'Orchestra' });
    assert.equal(problemView({ kind: 'error', since: 1, canister: 'agora', count: 1 }).title, 'agora logged an error once');
    assert.equal(problemView({ kind: 'treasury_low', since: 1 }).title, 'The treasury cannot refill every canister once more');
    assert.equal(problemView({ kind: 'balances_unread', since: 1 }).title, 'The balances are not read, so refills are paused');
    assert.equal(problemView({ kind: 'unknown_program', since: 1, canister: 'a', runs: 'ab'.repeat(32), recorded: 'cd'.repeat(32) }).detail,
      'Runs abababababab, expected cdcdcdcdcdcd');
  });

  it('knows every kind the monitor sends, and shows a new one by its name', () => {
    for (const kind of ['stopped', 'empty', 'deleted', 'silent', 'frozen', 'waiting', 'low', 'unread'])
      assert.doesNotMatch(problemView({ kind, since: 1, canister: 'a' }).title, new RegExp(`^a ${kind}$`));
    assert.deepEqual([problemView({ kind: 'on_fire', since: 1, canister: 'a' })].map((v) => [v.tone, v.title]), [['warn', 'a on fire']]);
  });
});
