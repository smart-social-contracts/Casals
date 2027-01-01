/** Hosted casals-monitor onboarding helpers (casals-monitor#4).
 *
 * A hosted monitor is consented to purely through this conductor's own
 * settings: `monitor_enabled`, `monitor_principal` (the service's identity) and
 * `monitor_service_url` (`<service base>/v1/<this conductor's canister id>`).
 * The Settings page uses these helpers to read the service's principal, build
 * the URL, register after saving, and show the registration status. Pure
 * functions are kept separate from fetches so they can be unit-tested.
 */

export interface MonitorServiceInfo {
  version?: string;
  principal: string;
  accepted_principals?: string[];
  public_base_urls?: string[];
  networks?: string[];
  registration_enabled?: boolean;
  poll_interval_secs?: { default: number; min: number; max: number };
  paymaster_interval_secs?: { default: number; min: number; max: number };
  consent_grace_secs?: number;
  terms_url?: string;
  how_to_consent?: { monitor_enabled: boolean; monitor_principal: string; monitor_service_url: string };
}

/** `stale`: no balance was stored for three polls in a row (casals-monitor#17); the monitor pauses top-ups. */
export type MonitorInstanceState = 'ok' | 'revoked' | 'unreachable' | 'stale';

export interface MonitorInstanceStatus {
  id: string;
  canister_id: string;
  label?: string;
  aliases?: string[];
  enabled: boolean;
  state: MonitorInstanceState;
  state_since?: number;
  state_detail?: string;
  consent: { ok: boolean; reason: string };
  paymaster_allowed?: boolean;
  cadence: { poll_interval_secs: number; paymaster_interval_secs: number };
  last_poll_ts: number;
  last_poll_error?: string;
  failures?: number;
  backoff_remaining_secs?: number;
  next_poll?: string | null;
  last_paymaster_ts?: number;
  canisters?: { total: number; ok: number; deleted: number; sampled: number };
  latest_sample_ts?: number;
  /** Seconds since the newest balance sample (or since registration while there is none). */
  sample_age_secs?: number;
  now?: number;
}

export interface RegisterResult {
  ok: boolean;
  status: number;
  created?: boolean;
  detail?: string;
  /** On 409: the values the conductor must have for the service to accept it. */
  required?: Record<string, unknown>;
}

const V1_INSTANCE_RE = /^(https?:\/\/[^/]+)\/v1\/([^/?#]+)\/?$/i;

/** Normalise a pasted base URL: trim, drop trailing slash and any `/v1/...` tail. */
export function normalizeMonitorBase(input: string): string {
  const s = (input || '').trim();
  if (!s) return '';
  const m = s.match(V1_INSTANCE_RE);
  if (m) return m[1];
  return s.replace(/\/v1\/?$/i, '').replace(/\/+$/, '');
}

/** `https://host/v1/<id>` → `https://host`; empty when the URL is not a `/v1/<id>` URL. */
export function monitorBaseFromInstanceUrl(url: string): string {
  const m = (url || '').trim().match(V1_INSTANCE_RE);
  return m ? m[1] : '';
}

/** `https://host/v1/<id>` → `<id>`; empty when the URL is not a `/v1/<id>` URL. */
export function instanceIdFromInstanceUrl(url: string): string {
  const m = (url || '').trim().match(V1_INSTANCE_RE);
  return m ? m[2] : '';
}

export function instanceUrlFor(base: string, canisterId: string): string {
  const b = normalizeMonitorBase(base);
  if (!b || !canisterId) return '';
  return `${b}/v1/${canisterId}`;
}

/** Must Settings re-read `<base>/v1/service` before saving? True when the base URL
 *  field names a service other than the one the instance URL points at. */
export function serviceLookupNeeded(base: string, instanceUrl: string): boolean {
  const b = normalizeMonitorBase(base);
  return Boolean(b) && b !== monitorBaseFromInstanceUrl(instanceUrl);
}

/** Does a saved `monitor_service_url` already point this conductor at `base`? */
export function isHostedUrlFor(url: string, base: string, canisterId: string): boolean {
  return Boolean(url) && url.trim().replace(/\/$/, '') === instanceUrlFor(base, canisterId);
}

function formatAge(secs: number): string {
  const days = Math.floor(secs / 86_400);
  if (days >= 1) return `${days} day${days > 1 ? 's' : ''}`;
  const hours = Math.floor(secs / 3_600);
  return hours >= 1 ? `${hours} hour${hours > 1 ? 's' : ''}` : `${Math.max(1, Math.round(secs / 60))} minute${secs < 90 ? '' : 's'}`;
}

export function describeMonitorState(st: MonitorInstanceStatus | null | undefined): string {
  if (!st) return 'not registered';
  if (!st.enabled) return 'disabled (consent withdrawn)';
  switch (st.state) {
    case 'ok':
      return 'active';
    case 'revoked':
      return `consent revoked — ${st.consent?.reason || st.state_detail || 'settings changed'}`;
    case 'unreachable':
      return 'conductor unreachable from the monitor';
    case 'stale':
      return `balances not read${st.sample_age_secs ? ` for ${formatAge(st.sample_age_secs)}` : ''} — top-ups paused`;
    default:
      return String(st.state);
  }
}

export const howOften = (secs: number): string => `every ${formatAge(secs).replace(/^1 /, '')}`;

/** One thing the monitor found wrong (casals-monitor `report.build_health`). */
export interface HealthProblem {
  kind: string;
  since: number;
  canister?: string;
  canister_id?: string;
  section?: string;
  stand?: string;
  count?: number;
  text?: string;
  cycles?: number;
  runs?: string;
  recorded?: string;
}

/** `GET <monitor>/health`. */
export interface MonitorHealth {
  now: number;
  state: string;
  state_detail?: string;
  /** When the last whole check ran; 0 before the first. */
  checked_at: number;
  interval_secs: number;
  stale: boolean;
  canisters: { total: number; running: number; stopped_from_casals: number };
  /** On how many canisters the monitor may read the log, and which wrote more than their log holds between two checks. */
  logs: { read: number; lost: string[] };
  treasury: { balance: number; available: number; read_at: number };
  /** Confirmed addresses that get the alarm emails. */
  mailed_to: number;
  problems: HealthProblem[];
}

/** `url` is '' when the orchestra has no monitor, null when the conductor did not say; `status` is 0 when nothing answered. */
export interface HealthReply {
  url: string | null;
  status: number;
  health: MonitorHealth | null;
}

/** `none`: nothing is known. It must never look like `good`. */
export type HealthTone = 'good' | 'warn' | 'bad' | 'none';

export interface HealthHeadline {
  tone: HealthTone;
  title: string;
  text: string;
  /** The answer is in Settings. */
  settings?: boolean;
}

const times = (n = 1) => (n === 1 ? 'once' : `${n} times`);

const PROBLEMS: Record<string, { tone: HealthTone; who?: string; says: (p: HealthProblem) => string; href: string; page: string }> = {
  stopped: { tone: 'bad', says: () => 'is stopped', href: '/orchestra', page: 'Orchestra' },
  empty: { tone: 'bad', says: () => 'has no program', href: '/orchestra', page: 'Orchestra' },
  deleted: { tone: 'bad', says: () => 'no longer exists', href: '/orchestra', page: 'Orchestra' },
  silent: { tone: 'bad', says: () => 'does not answer', href: '/orchestra', page: 'Orchestra' },
  frozen: { tone: 'bad', says: () => 'is frozen: it has no cycles left', href: '/cycles', page: 'Cycles' },
  waiting: { tone: 'bad', says: () => 'waits for a refill that the treasury cannot pay', href: '/cycles', page: 'Cycles' },
  crash: { tone: 'bad', says: (p) => `crashed ${times(p.count)}`, href: '/orchestra', page: 'Orchestra' },
  unknown_program: { tone: 'bad', says: () => 'runs a program Casals does not know', href: '/artifacts', page: 'Artifacts' },
  error: { tone: 'warn', says: (p) => `logged an error ${times(p.count)}`, href: '/orchestra', page: 'Orchestra' },
  low: { tone: 'warn', says: () => 'is low on cycles', href: '/cycles', page: 'Cycles' },
  unread: { tone: 'warn', says: () => 'has a balance nobody could read', href: '/settings', page: 'Settings' },
  treasury_low: { tone: 'warn', who: 'The treasury', says: () => 'cannot refill every canister once more', href: '/cycles', page: 'Cycles' },
  balances_unread: { tone: 'bad', who: 'The balances', says: () => 'are not read, so refills are paused', href: '/settings', page: 'Settings' },
};

/** How a problem reads on the page. One of a newer monitor that this page does not know is shown by its name. */
export function problemView(p: HealthProblem): { tone: HealthTone; title: string; detail: string; href: string; page: string } {
  const known = PROBLEMS[p.kind] ?? { tone: 'warn' as const, who: 'The orchestra', says: () => p.kind.replaceAll('_', ' '), href: '/orchestra', page: 'Orchestra' };
  const programs = p.runs ? `Runs ${p.runs.slice(0, 12)}, expected ${(p.recorded ?? '').slice(0, 12)}` : '';
  return { tone: known.tone, title: `${p.canister || known.who} ${known.says(p)}`, detail: p.text || programs, href: known.href, page: known.page };
}

/** The one sentence on top of the Health page. Whenever the monitor does not say that all is well, neither does this. */
export function healthHeadline({ url, status, health }: HealthReply): HealthHeadline {
  if (status === 401 || status === 403)
    return { tone: 'none', title: 'You cannot read the health of this orchestra', text: 'The monitor shows it to readers of the whole orchestra.' };
  if (url === null)
    return { tone: 'bad', title: 'Casals itself does not answer', text: 'Its conductor canister may be stopped or out of cycles, or your connection is down.' };
  if (!url) return { tone: 'none', title: 'Nobody watches this orchestra', text: 'Set a monitor to get this page and the alarm emails.', settings: true };
  if (status === 404)
    return { tone: 'none', title: 'The monitor has no health report', text: 'It is an older version, or this orchestra is not registered with it.', settings: true };
  if (!health)
    return { tone: 'bad', title: 'The monitor does not answer', text: 'Until it does, nobody watches the canisters and no alarm emails are sent.' };
  if (health.state !== 'ok')
    return { tone: 'bad', title: 'The monitor stopped watching this orchestra', text: health.state_detail || health.state, settings: true };
  const every = `Checks run ${howOften(health.interval_secs)}`;
  if (!health.checked_at)
    return health.stale
      ? { tone: 'bad', title: 'The monitor has not managed one check yet', text: `${every}, but no canister has answered it. Until one does, nobody watches them.` }
      : { tone: 'none', title: 'The first check is still to come', text: `${every}.` };
  if (health.stale)
    return { tone: 'bad', title: `The last check was ${formatAge(health.now - health.checked_at)} ago`, text: `${every}, so the monitor has a problem of its own. What is below may be over, and new problems are not seen.` };
  const bad = health.problems.filter((p) => problemView(p).tone === 'bad').length;
  const rest = health.problems.length - bad;
  const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
  if (bad) return { tone: 'bad', title: count(bad, 'problem', 'problems'), text: rest ? `And ${count(rest, 'thing', 'things')} to keep an eye on.` : 'Look at the list below.' };
  if (rest) return { tone: 'warn', title: count(rest, 'thing to keep an eye on', 'things to keep an eye on'), text: 'Nothing is down.' };
  const { total, running, stopped_from_casals } = health.canisters;
  const quiet = total - running - stopped_from_casals;
  if (quiet > 0) return { tone: 'warn', title: `${count(quiet, 'canister', 'canisters')} did not answer the last check`, text: 'A release may be running. If the next check finds the same, it is a problem.' };
  return { tone: 'good', title: 'No problems found', text: `All ${total} canisters were checked.` };
}

type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

/** The monitor's per-instance routes take the conductor's read key as a bearer. */
function _bearer(readKey: string): Record<string, string> {
  return readKey ? { authorization: `Bearer ${readKey}` } : {};
}

function _signal(ms: number): AbortSignal | undefined {
  if (typeof AbortSignal !== 'undefined' && 'timeout' in AbortSignal) return AbortSignal.timeout(ms);
  return undefined;
}

/** `GET <base>/v1/service`. Throws with a readable message on failure. */
export async function fetchMonitorService(base: string, fetchFn: FetchLike = fetch): Promise<MonitorServiceInfo> {
  const b = normalizeMonitorBase(base);
  if (!b) throw new Error('Enter the monitor service URL (e.g. https://service.ic-casals.tech)');
  const res = await fetchFn(`${b}/v1/service`, {
    headers: { accept: 'application/json' },
    signal: _signal(15_000),
  });
  if (!res.ok) throw new Error(`Monitor service answered ${res.status} for /v1/service`);
  const info = (await res.json()) as MonitorServiceInfo;
  if (!info?.principal) throw new Error('Monitor service did not report a principal');
  return info;
}

/** `POST <base>/v1/instances` — the service verifies this conductor's on-chain
 *  settings; nothing else is sent. Never throws: HTTP outcomes come back as data. */
export async function registerWithMonitor(
  base: string,
  canisterId: string,
  opts: { pollIntervalSecs?: number; label?: string } = {},
  fetchFn: FetchLike = fetch,
): Promise<RegisterResult> {
  const b = normalizeMonitorBase(base);
  if (!b || !canisterId) return { ok: false, status: 0, detail: 'missing monitor base URL or canister id' };
  const body: Record<string, unknown> = { canister_id: canisterId };
  if (opts.pollIntervalSecs) body.poll_interval_secs = opts.pollIntervalSecs;
  if (opts.label) body.label = opts.label;
  try {
    const res = await fetchFn(`${b}/v1/instances`, {
      method: 'POST',
      headers: { accept: 'application/json', 'content-type': 'application/json' },
      body: JSON.stringify(body),
      signal: _signal(60_000),
    });
    let payload: any = null;
    try {
      payload = await res.json();
    } catch {
      /* non-JSON error body */
    }
    if (res.ok) return { ok: true, status: res.status, created: Boolean(payload?.created) };
    const detail = payload?.detail;
    if (detail && typeof detail === 'object') {
      return { ok: false, status: res.status, detail: String(detail.error ?? ''), required: detail.required };
    }
    return { ok: false, status: res.status, detail: typeof detail === 'string' ? detail : `HTTP ${res.status}` };
  } catch (e: any) {
    return { ok: false, status: 0, detail: e?.message ?? 'network error' };
  }
}

/** Public hosted monitor. Used when this conductor has not saved a monitor URL yet. */
export const HOSTED_MONITOR_BASE = 'https://service.ic-casals.tech';

export interface NotificationConfirmResult {
  ok: boolean;
  status: string;
  detail?: string;
}

/** Ask the monitor to email a confirmation link for an address saved on `canisterId`. */
export async function requestNotificationConfirmation(
  base: string,
  canisterId: string,
  email: string,
  principal: string,
  fetchFn: FetchLike = fetch,
  readKey = '',
): Promise<NotificationConfirmResult> {
  const b = normalizeMonitorBase(base);
  if (!b) return { ok: false, status: 'error', detail: 'no monitor' };
  try {
    const res = await fetchFn(`${b}/v1/notification-email/request`, {
      method: 'POST',
      headers: { accept: 'application/json', 'content-type': 'application/json', ..._bearer(readKey) },
      body: JSON.stringify({ canister_id: canisterId, email, principal }),
      signal: _signal(30_000),
    });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = payload?.detail;
      return {
        ok: false,
        status: 'error',
        detail: typeof detail === 'string' ? detail : `HTTP ${res.status}`,
      };
    }
    return { ok: true, status: String(payload?.status ?? 'sent'), detail: payload?.detail };
  } catch (e: any) {
    return { ok: false, status: 'error', detail: e?.message ?? 'network error' };
  }
}

/** Whether the monitor has already accepted `email` for this conductor. */
export async function notificationEmailConfirmed(
  base: string,
  canisterId: string,
  email: string,
  principal: string,
  fetchFn: FetchLike = fetch,
  readKey = '',
): Promise<boolean> {
  const b = normalizeMonitorBase(base);
  if (!b || !email || !principal) return false;
  try {
    const q = new URLSearchParams({ canister_id: canisterId, email, principal });
    const res = await fetchFn(`${b}/v1/notification-email/status?${q}`, {
      headers: { accept: 'application/json', ..._bearer(readKey) },
      signal: _signal(15_000),
    });
    if (!res.ok) return false;
    const payload = await res.json();
    return Boolean(payload?.confirmed);
  } catch {
    return false;
  }
}

/** `GET <instance url>/status`; null when unreachable or not registered (404). */
export async function fetchMonitorInstanceStatus(
  instanceUrl: string,
  fetchFn: FetchLike = fetch,
  readKey = '',
): Promise<MonitorInstanceStatus | null> {
  const u = (instanceUrl || '').trim().replace(/\/$/, '');
  if (!u) return null;
  try {
    const res = await fetchFn(`${u}/status`, { headers: { accept: 'application/json', ..._bearer(readKey) }, signal: _signal(15_000) });
    if (!res.ok) return null;
    return (await res.json()) as MonitorInstanceStatus;
  } catch {
    return null;
  }
}
