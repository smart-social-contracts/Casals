// A frontend bundle's asset policy, `.ic-assets.json5`, resolved per file into `.casals-assets.json`: the same file,
// byte for byte, as `casals_cli/ic_assets.py` writes (`properties_file`). The conductor reads the headers, caching and
// flags of a frontend's files only from that file, so a bundle uploaded from the browser carries it too.
//
// A port, line by line, of the CLI's rules: the same JSON5 subset, the same globs, later rules winning per key, and
// the output of Python's `json.dumps(…, sort_keys=True, ensure_ascii=False)`. Where Python would turn a value into
// text this port cannot reproduce exactly (a number with a fraction, a list where a text belongs), it refuses with
// PolicyError, so the page never sends another file than the command line would.
//
// Pure TypeScript (no IC imports): unit-tested with node:test.

export const POLICY_FILE = '.ic-assets.json5';
export const PROPERTIES_FILE = '.casals-assets.json';

export class PolicyError extends Error {}

/** dfx's "standard" security policy, verbatim (`STANDARD_HEADERS` in casals_cli/ic_assets.py). */
export const STANDARD_HEADERS: Record<string, string> = {
  'Content-Security-Policy':
    "default-src 'self';script-src 'self';connect-src 'self' http://localhost:* " +
    "https://icp0.io https://*.icp0.io https://icp-api.io;img-src 'self' data:;" +
    "style-src * 'unsafe-inline';style-src-elem * 'unsafe-inline';font-src *;" +
    "object-src 'none';base-uri 'self';frame-ancestors 'none';form-action 'self';" +
    'upgrade-insecure-requests;',
  'Permissions-Policy':
    'accelerometer=(), ambient-light-sensor=(), autoplay=(), battery=(), camera=(), ' +
    'clipboard-read=(), clipboard-write=(self), conversion-measurement=(), cross-origin-isolated=(), ' +
    'display-capture=(), document-domain=(), encrypted-media=(), execution-while-not-rendered=(), ' +
    'execution-while-out-of-viewport=(), focus-without-user-activation=(), fullscreen=(), ' +
    'gamepad=(), geolocation=(), gyroscope=(), hid=(), idle-detection=(), interest-cohort=(), ' +
    'keyboard-map=(), magnetometer=(), microphone=(), midi=(), navigation-override=(), payment=(), ' +
    'picture-in-picture=(), publickey-credentials-get=(), screen-wake-lock=(), serial=(), ' +
    'speaker-selection=(), sync-script=(), sync-xhr=(self), trust-token-redemption=(), ' +
    'usb=(), vertical-scroll=(), web-share=(), window-placement=(), xr-spatial-tracking=()',
  'X-Frame-Options': 'DENY',
  'Referrer-Policy': 'same-origin',
  'Strict-Transport-Security': 'max-age=31536000; includeSubDomains',
  'X-Content-Type-Options': 'nosniff',
  'X-XSS-Protection': '1; mode=block',
};

// ── values as Python's json.loads gives them ────────────────────────────────

/** A JSON number with a fraction or exponent (or NaN, Infinity): a Python float. Kept as its text. */
export class PyFloat {
  readonly text: string;
  constructor(text: string) {
    this.text = text;
  }
}
/** Python's json.loads values: an int is a bigint, an object keeps its keys in order (the last of a duplicate wins). */
export type PyValue = null | boolean | bigint | PyFloat | string | PyValue[] | Map<string, PyValue>;

// ── the JSON5 subset (parse_json5) ──────────────────────────────────────────

const ID_CHARS = new Set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_$-');
/** The characters Python's str.isspace() is true for (str.strip() drops them). */
const PY_SPACE = new Set(
  '\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000',
);
/** Python's `not s.strip()`: s holds nothing but whitespace (or nothing). */
const isSpace = (s: string) => Array.from(s).every((c) => PY_SPACE.has(c));

function findFrom(cs: string[], needle: string, from: number): number {
  const n = [...needle];
  for (let i = Math.max(0, from); i + n.length <= cs.length; i++) {
    if (n.every((c, k) => cs[i + k] === c)) return i;
  }
  return -1;
}
const startsAt = (cs: string[], needle: string, i: number) => [...needle].every((c, k) => cs[i + k] === c);

/** The JSON text casals_cli/ic_assets.py's parse_json5 hands to json.loads: comments dropped, trailing commas
 *  dropped, unquoted keys and single-quoted strings quoted. Works on code points, as Python indexes a str. */
export function json5ToJson(text: string): string {
  const cs = Array.from(text);
  const out: string[] = [];
  const n = cs.length;
  const lastSignificant = () => {
    for (let j = out.length - 1; j >= 0; j--) if (!isSpace(out[j])) return out[j];
    return '';
  };
  let i = 0;
  while (i < n) {
    const ch = cs[i];
    if (ch === '"' || ch === "'") {
      let j = i + 1;
      while (j < n && cs[j] !== ch) j += cs[j] === '\\' ? 2 : 1;
      let body = cs.slice(i + 1, j).join('');
      if (ch === "'") body = body.split("\\'").join("'").split('"').join('\\"');
      out.push('"' + body + '"');
      i = j + 1;
    } else if (startsAt(cs, '//', i)) {
      i = findFrom(cs, '\n', i);
      i = i < 0 ? n : i;
    } else if (startsAt(cs, '/*', i)) {
      i = findFrom(cs, '*/', i + 2);
      i = i < 0 ? n : i + 2;
    } else if (ch === '}' || ch === ']') {
      if (lastSignificant() === ',') {
        let last = -1;
        out.forEach((o, k) => {
          if (o === ',') last = k;
        });
        out[last] = '';
      }
      out.push(ch);
      i += 1;
    } else if (ID_CHARS.has(ch) && ['{', ','].includes(lastSignificant()) && !/^[0-9]$/.test(ch) && ch !== '-') {
      let j = i;
      while (j < n && ID_CHARS.has(cs[j])) j += 1;
      const word = cs.slice(i, j).join('');
      let k = j;
      while (k < n && isSpace(cs[k])) k += 1;
      out.push(k < n && cs[k] === ':' ? '"' + word + '"' : word);
      i = j;
    } else {
      out.push(ch);
      i += 1;
    }
  }
  return out.join('');
}

/** Python's json.loads, as far as a policy needs it: NaN and Infinity are floats, ints keep every digit, raw control
 *  characters in a string are an error, and a string may not hold a lone surrogate (the CLI could not write it). */
export function pyJsonLoads(text: string): PyValue {
  let i = 0;
  const ws = () => {
    while (i < text.length && ' \t\n\r'.includes(text[i])) i++;
  };
  const fail = (what: string): never => {
    throw new PolicyError(`${POLICY_FILE} is not valid: ${what} at character ${i}`);
  };
  const value = (): PyValue => {
    ws();
    const c = text[i];
    if (c === '{') {
      i++;
      const obj = new Map<string, PyValue>();
      ws();
      if (text[i] === '}') {
        i++;
        return obj;
      }
      for (;;) {
        ws();
        if (text[i] !== '"') fail('expected a quoted key');
        const key = str();
        ws();
        if (text[i] !== ':') fail("expected ':'");
        i++;
        obj.set(key, value()); // a key given twice keeps its first place and its last value, as in a Python dict
        ws();
        if (text[i] === ',') {
          i++;
          continue;
        }
        if (text[i] === '}') {
          i++;
          return obj;
        }
        fail("expected ',' or '}'");
      }
    }
    if (c === '[') {
      i++;
      const arr: PyValue[] = [];
      ws();
      if (text[i] === ']') {
        i++;
        return arr;
      }
      for (;;) {
        arr.push(value());
        ws();
        if (text[i] === ',') {
          i++;
          continue;
        }
        if (text[i] === ']') {
          i++;
          return arr;
        }
        fail("expected ',' or ']'");
      }
    }
    if (c === '"') return str();
    for (const [word, v] of [
      ['null', null],
      ['true', true],
      ['false', false],
      ['NaN', new PyFloat('NaN')],
      ['Infinity', new PyFloat('Infinity')],
      ['-Infinity', new PyFloat('-Infinity')],
    ] as [string, PyValue][]) {
      if (text.startsWith(word, i)) {
        i += word.length;
        return v;
      }
    }
    const m = /^(-?(?:0|[1-9]\d*))(\.\d+)?([eE][-+]?\d+)?/.exec(text.slice(i));
    if (!m) fail('expected a value');
    i += m![0].length;
    return m![2] || m![3] ? new PyFloat(m![0]) : BigInt(m![1]);
  };
  const str = (): string => {
    i++; // the opening quote
    let s = '';
    for (;;) {
      if (i >= text.length) fail('unterminated string');
      const c = text[i];
      if (c === '"') {
        i++;
        break;
      }
      if (c.charCodeAt(0) < 0x20) fail('a control character in a string');
      if (c !== '\\') {
        s += c;
        i++;
        continue;
      }
      const e = text[i + 1];
      const simple: Record<string, string> = { '"': '"', '\\': '\\', '/': '/', b: '\b', f: '\f', n: '\n', r: '\r', t: '\t' };
      if (e in simple) {
        s += simple[e];
        i += 2;
        continue;
      }
      if (e !== 'u' || !/^[0-9a-fA-F]{4}$/.test(text.slice(i + 2, i + 6))) fail('an invalid escape');
      s += String.fromCharCode(parseInt(text.slice(i + 2, i + 6), 16));
      i += 6;
    }
    if (/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(s)) {
      throw new PolicyError(`${POLICY_FILE} holds a lone surrogate in a string`);
    }
    return s;
  };
  const v = value();
  ws();
  if (i !== text.length) fail('extra data');
  return v;
}

export function parseJson5(text: string): PyValue {
  return pyJsonLoads(json5ToJson(text));
}

export type Rule = Map<string, PyValue>;

export function rulesFrom(text: string): Rule[] {
  const doc = parseJson5(text);
  return Array.isArray(doc) ? doc.filter((r): r is Rule => r instanceof Map) : [];
}

// ── Python's str() and truth, where a policy needs them ────────────────────

const unsupported = (what: string): never => {
  throw new PolicyError(`${POLICY_FILE}: ${what}`);
};

/** Python's `str(v)` for a value read from JSON, or a refusal where this port could differ. */
export function pyStr(v: PyValue, what: string): string {
  if (typeof v === 'string') return v;
  if (v === true) return 'True';
  if (v === false) return 'False';
  if (v === null) return 'None';
  if (typeof v === 'bigint') return v.toString();
  return unsupported(`${what} is a ${v instanceof PyFloat ? 'number with a fraction' : Array.isArray(v) ? 'list' : 'object'}; write it as a text`);
}

function pyTruthy(v: PyValue | undefined): boolean {
  if (v === undefined || v === null || v === false || v === '' || v === 0n) return false;
  if (v instanceof PyFloat) return !(v.text === '0.0' || /^-?0(\.0+)?([eE][-+]?\d+)?$/.test(v.text));
  if (Array.isArray(v)) return v.length > 0;
  if (v instanceof Map) return v.size > 0;
  return true;
}

// ── globs (glob_match) ──────────────────────────────────────────────────────

function expandBraces(glob: string[]): string[][] {
  const i = glob.indexOf('{');
  const j = i >= 0 ? glob.indexOf('}', i) : -1;
  if (i < 0 || j < 0) return [glob];
  const alts: string[][] = [[]];
  for (const c of glob.slice(i + 1, j)) {
    if (c === ',') alts.push([]);
    else alts[alts.length - 1].push(c);
  }
  return alts.flatMap((alt) => expandBraces([...glob.slice(0, i), ...alt, ...glob.slice(j + 1)]));
}

function inClass(cls: string[], ch: string): boolean {
  const negate = cls[0] === '!' || cls[0] === '^';
  const body = negate ? cls.slice(1) : cls;
  let hit = false;
  let k = 0;
  const cp = (s: string) => s.codePointAt(0)!;
  while (k < body.length) {
    if (k + 2 < body.length && body[k + 1] === '-') {
      hit = hit || (cp(body[k]) <= cp(ch) && cp(ch) <= cp(body[k + 2]));
      k += 3;
    } else {
      hit = hit || body[k] === ch;
      k += 1;
    }
  }
  return hit !== negate;
}

function matchAt(g: string[], i: number, p: string[], j: number): boolean {
  while (i < g.length) {
    const c = g[i];
    if (c === '*' && g[i + 1] === '*') {
      const k = g[i + 2] === '/' ? i + 3 : i + 2;
      for (let jj = j; jj <= p.length; jj++) if (matchAt(g, k, p, jj)) return true;
      return false;
    }
    if (c === '*') {
      let jj = j;
      for (;;) {
        if (matchAt(g, i + 1, p, jj)) return true;
        if (jj >= p.length || p[jj] === '/') return false;
        jj += 1;
      }
    }
    if (c === '?') {
      if (j < p.length && p[j] !== '/') {
        i += 1;
        j += 1;
        continue;
      }
      return false;
    }
    if (c === '[' && g.indexOf(']', i) > i) {
      const end = g.indexOf(']', i);
      if (j < p.length && inClass(g.slice(i + 1, end), p[j])) {
        i = end + 1;
        j += 1;
        continue;
      }
      return false;
    }
    if (j < p.length && p[j] === c) {
      i += 1;
      j += 1;
      continue;
    }
    return false;
  }
  return j === p.length;
}

/** globset semantics as dfx uses them: `**` crosses `/`, `*`/`?` do not, `{a,b}` alternation, `[...]` classes;
 *  matched against the path relative to the dist root, no leading slash. */
export function globMatch(glob: string, path: string): boolean {
  const p = Array.from(path.replace(/^\/+/, ''));
  return expandBraces(Array.from(glob)).some((g) => matchAt(g, 0, p, 0));
}

// ── per-file properties (properties_for) ────────────────────────────────────

export interface AssetProps {
  headers: Map<string, string> | null;
  /** A whole number, or (as Python's isinstance(…, int) lets through) true or false. */
  max_age: bigint | boolean | null;
  allow_raw_access: boolean | null;
  enable_aliasing: boolean | null;
}

export function propertiesFor(key: string, rules: Rule[]): AssetProps {
  const headers = new Map<string, string>();
  let spoke = false;
  const props: AssetProps = { headers: null, max_age: null, allow_raw_access: null, enable_aliasing: null };
  for (const rule of rules) {
    const m = rule.get('match');
    if (!globMatch(pyTruthy(m) ? pyStr(m!, 'a match') : '', key)) continue;
    const policy = rule.get('security_policy');
    if (policy === 'standard' || policy === 'hardened') {
      for (const [k, v] of Object.entries(STANDARD_HEADERS)) headers.set(k, v);
      spoke = true;
    }
    const h = rule.get('headers');
    if (h instanceof Map) {
      for (const [k, v] of h) headers.set(k, pyStr(v, `the header ${k}`));
      spoke = true;
    }
    const cache = rule.get('cache');
    if (cache instanceof Map) {
      const age = cache.get('max_age');
      if (typeof age === 'bigint' || typeof age === 'boolean') props.max_age = age;
    }
    for (const flag of ['allow_raw_access', 'enable_aliasing'] as const) {
      const v = rule.get(flag);
      if (typeof v === 'boolean') props[flag] = v;
    }
  }
  props.headers = spoke ? headers : null;
  return props;
}

export function anyProperties(p: AssetProps): boolean {
  return p.headers !== null || p.max_age !== null || p.allow_raw_access !== null || p.enable_aliasing !== null;
}

// ── Python's json.dumps(sort_keys=True, ensure_ascii=False) ─────────────────

/** Python's `sorted()` on str: by code point. */
function byCodePoint(a: string, b: string): number {
  const x = Array.from(a, (c) => c.codePointAt(0)!);
  const y = Array.from(b, (c) => c.codePointAt(0)!);
  for (let k = 0; k < Math.min(x.length, y.length); k++) if (x[k] !== y[k]) return x[k] < y[k] ? -1 : 1;
  return x.length - y.length;
}

const SHORT_ESCAPES: Record<string, string> = { '"': '\\"', '\\': '\\\\', '\n': '\\n', '\r': '\\r', '\t': '\\t', '\b': '\\b', '\f': '\\f' };

function pyQuote(s: string): string {
  let out = '"';
  for (const c of s) {
    if (c in SHORT_ESCAPES) out += SHORT_ESCAPES[c];
    else if (c.charCodeAt(0) < 0x20) out += '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0');
    else out += c;
  }
  return out + '"';
}

type Out = null | boolean | bigint | string | Map<string, Out>;

export function pyJsonDumps(v: Out): string {
  if (v === null) return 'null';
  if (v === true) return 'true';
  if (v === false) return 'false';
  if (typeof v === 'bigint') return v.toString();
  if (typeof v === 'string') return pyQuote(v);
  const keys = [...v.keys()].sort(byCodePoint);
  if (!keys.length) return '{}';
  return '{' + keys.map((k) => `${pyQuote(k)}: ${pyJsonDumps(v.get(k)!)}`).join(', ') + '}';
}

function asOut(p: AssetProps): Out {
  return new Map<string, Out>([
    ['headers', p.headers ? new Map<string, Out>(p.headers) : null],
    ['max_age', p.max_age],
    ['allow_raw_access', p.allow_raw_access],
    ['enable_aliasing', p.enable_aliasing],
  ]);
}

// ── the file (properties_file) ──────────────────────────────────────────────

/** The `.casals-assets.json` text for a bundle's files (paths relative to its root, the manifest left out), or null
 *  when the bundle has no `.ic-assets.json5` at its root. Throws PolicyError where the CLI's file could differ. */
export function propertiesFileText(files: { path: string; bytes: Uint8Array }[]): string | null {
  const policy = files.find((f) => f.path === POLICY_FILE);
  if (!policy) return null;
  let text: string;
  try {
    text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(policy.bytes);
  } catch {
    throw new PolicyError(`${POLICY_FILE} is not UTF-8`);
  }
  const rules = rulesFrom(text);
  const kept = new Map<string, Out>();
  for (const f of files) {
    const props = propertiesFor(`/${f.path}`, rules);
    if (anyProperties(props)) kept.set(`/${f.path}`, asOut(props));
  }
  const out = pyJsonDumps(kept);
  if (/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(out)) {
    throw new PolicyError(`${POLICY_FILE} names a file whose path holds a lone surrogate`);
  }
  return out;
}

/** The headers `.casals-assets.json` gives each file, for the upload page to show: path → header names. */
export function resolvedHeaderNames(propertiesText: string): Record<string, string[]> {
  const doc = JSON.parse(propertiesText) as Record<string, { headers: Record<string, string> | null }>;
  return Object.fromEntries(Object.entries(doc).map(([path, p]) => [path, Object.keys(p.headers ?? {}).sort(byCodePoint)]));
}
