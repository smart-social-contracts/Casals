/**
 * Candid bytes as Candid text, without the type the receiving canister expects.
 * A Candid message carries its own type table, so every value in it can be shown.
 * Field names travel as hashes: a name from `CANDID_LABELS` (or the caller's own
 * list) replaces its hash, any other stays a number, which Candid text accepts
 * (`4_195_627 = …`). Pure: node:test imports it directly.
 */

export interface DecodedArg {
  /** byte count */
  size: number;
  /** no bytes at all, or the empty argument list `()` */
  empty: boolean;
  /** every byte, as lowercase hex */
  hex: string;
  /** the message as Candid text; null when the bytes are not a Candid message */
  text: string | null;
  /** why the bytes could not be read as Candid */
  error?: string;
}

/** Field names worth recognising in install and upgrade arguments. */
export const CANDID_LABELS: readonly string[] = [
  'Init', 'Upgrade', 'Reinstall', 'Ok', 'Err', 'ok', 'err', 'Some', 'None',
  'set_permissions', 'prepare', 'commit', 'manage_permissions', 'permission', 'permissions',
  'admin', 'admins', 'owner', 'owners', 'controller', 'controllers', 'custodian', 'custodians',
  'principal', 'principals', 'canister_id', 'canister', 'id', 'ids', 'name', 'key', 'value', 'values',
  'config', 'settings', 'mode', 'version', 'enabled', 'disabled', 'threshold', 'signers', 'members',
  'commander', 'commanders', 'top_commander', 'capabilities', 'weight', 'policy', 'role', 'roles',
  'user', 'users', 'amount', 'fee', 'memo', 'to', 'from', 'account', 'subaccount', 'ledger', 'ledger_id',
  'index', 'index_id', 'token', 'symbol', 'decimals', 'minting_account', 'initial_balances', 'metadata',
  'archive_options', 'feature_flags', 'transfer_fee', 'token_name', 'token_symbol', 'status', 'message',
  'time', 'timestamp', 'expires_at', 'data', 'payload', 'args', 'arg', 'method', 'store', 'frontend',
  'backend', 'url', 'domain', 'origin', 'origins', 'path', 'paths', 'title', 'release', 'until_ns',
  'files', 'body', 'content', 'content_type', 'headers', 'realm', 'realm_name', 'registry', 'treasury',
  'multisig', 'baton', 'casals', 'conductor', 'reader', 'readers', 'writer', 'writers', 'public',
];

/** The 32-bit hash Candid sends in place of a field name. */
export function candidLabelHash(label: string): number {
  let h = 0;
  for (const b of new TextEncoder().encode(label)) h = (h * 223 + b) >>> 0;
  return h;
}

const BASE32 = 'abcdefghijklmnopqrstuvwxyz234567';
const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    t[n] = c >>> 0;
  }
  return t;
})();

function crc32(bytes: Uint8Array): number {
  let c = 0xffffffff;
  for (const b of bytes) c = CRC_TABLE[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

/** A principal's bytes in their textual form (`aaaaa-aa`, `rrkah-fqaaa-aaaaa-aaaaq-cai`, …). */
export function principalText(bytes: Uint8Array): string {
  const crc = crc32(bytes);
  const all = new Uint8Array(4 + bytes.length);
  all[0] = crc >>> 24; all[1] = (crc >>> 16) & 0xff; all[2] = (crc >>> 8) & 0xff; all[3] = crc & 0xff;
  all.set(bytes, 4);
  let out = '';
  let bits = 0;
  let value = 0;
  for (const b of all) {
    value = (value << 8) | b;
    bits += 8;
    while (bits >= 5) {
      out += BASE32[(value >>> (bits - 5)) & 31];
      bits -= 5;
    }
  }
  if (bits > 0) out += BASE32[(value << (5 - bits)) & 31];
  return out.match(/.{1,5}/g)?.join('-') ?? '';
}

/** Whether `s` is a principal in its textual form: base32 groups whose checksum matches. */
export function isPrincipalText(s: string): boolean {
  const t = s.trim();
  if (!/^[a-z2-7]{1,5}(-[a-z2-7]{1,5})*$/.test(t)) return false;
  const raw = t.replace(/-/g, '');
  let bits = 0;
  let value = 0;
  const out: number[] = [];
  for (const ch of raw) {
    value = (value << 5) | BASE32.indexOf(ch);
    bits += 5;
    if (bits >= 8) {
      out.push((value >>> (bits - 8)) & 0xff);
      bits -= 8;
    }
  }
  if (out.length < 4 || out.length > 33) return false;
  return principalText(Uint8Array.from(out.slice(4))) === t;
}

export function bytesToHex(bytes: Uint8Array): string {
  let s = '';
  for (const b of bytes) s += b.toString(16).padStart(2, '0');
  return s;
}

/** Lowercase or uppercase hex → bytes; null when it is not whole bytes of hex. */
export function hexToBytes(hex: string): Uint8Array | null {
  const s = hex.trim();
  if (s.length % 2 !== 0 || !/^[0-9a-fA-F]*$/.test(s)) return null;
  const out = new Uint8Array(s.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(s.slice(i * 2, i * 2 + 2), 16);
  return out;
}

/**
 * Characters that print as nothing or as something else, by Unicode property: controls (Cc), format characters
 * (Cf), line and paragraph separators, every space but the plain one, default-ignorable code points, and U+2800.
 * Shown as `\u{…}` wherever the page quotes text.
 */
const UNSEEN_SOURCE = '[\\p{Cc}\\p{Cf}\\p{Zl}\\p{Zp}\\p{Default_Ignorable_Code_Point}\\u2800]|(?! )\\p{Zs}';
const UNSEEN = new RegExp(UNSEEN_SOURCE, 'u');
const UNSEEN_ALL = new RegExp(UNSEEN_SOURCE, 'gu');

/** Whether `s` holds a character that does not print as itself (line breaks and tabs count). */
export function hasUnseenCharacters(s: string): boolean {
  return UNSEEN.test(s);
}

/** `s` with every character that does not print as itself written `\u{…}`; line breaks and tabs stay as they are. */
export function escapeUnseen(s: string): string {
  return s.replace(UNSEEN_ALL, (ch) => (ch === '\n' || ch === '\r' || ch === '\t' ? ch : `\\u{${ch.codePointAt(0)!.toString(16)}}`));
}

/** `s` as a Candid text literal: quotes, backslashes and every unseen character escaped. */
export function quoteText(s: string): string {
  let out = '"';
  for (const ch of s) {
    if (ch === '"') out += '\\"';
    else if (ch === '\\') out += '\\\\';
    else if (ch === '\n') out += '\\n';
    else if (ch === '\r') out += '\\r';
    else if (ch === '\t') out += '\\t';
    else if (UNSEEN.test(ch)) out += `\\u{${ch.codePointAt(0)!.toString(16)}}`;
    else out += ch;
  }
  return out + '"';
}

function quoteBlob(bytes: Uint8Array): string {
  let out = 'blob "';
  for (const b of bytes) {
    if (b >= 0x20 && b < 0x7f && b !== 0x22 && b !== 0x5c) out += String.fromCharCode(b);
    else out += '\\' + b.toString(16).padStart(2, '0');
  }
  return out + '"';
}

class Reader {
  pos = 0;
  readonly bytes: Uint8Array;
  constructor(bytes: Uint8Array) {
    this.bytes = bytes;
  }

  byte(): number {
    if (this.pos >= this.bytes.length) throw new Error('the message ends early');
    return this.bytes[this.pos++];
  }

  take(n: number): Uint8Array {
    if (n > this.bytes.length - this.pos) throw new Error('the message ends early');
    const out = this.bytes.subarray(this.pos, this.pos + n);
    this.pos += n;
    return out;
  }

  uleb(): bigint {
    let result = 0n;
    let shift = 0n;
    for (;;) {
      const b = this.byte();
      result |= BigInt(b & 0x7f) << shift;
      shift += 7n;
      if (!(b & 0x80)) return result;
      if (shift > 700n) throw new Error('a number is too long');
    }
  }

  sleb(): bigint {
    let result = 0n;
    let shift = 0n;
    let b: number;
    do {
      b = this.byte();
      result |= BigInt(b & 0x7f) << shift;
      shift += 7n;
      if (shift > 700n) throw new Error('a number is too long');
    } while (b & 0x80);
    if (b & 0x40) result -= 1n << shift;
    return result;
  }

  count(): number {
    const n = this.uleb();
    if (n > BigInt(this.bytes.length) * 8n + 1024n) throw new Error('a length is larger than the message');
    return Number(n);
  }
}

type DataType = number; // < 0: primitive opcode, >= 0: index into the type table

type TableEntry =
  | { kind: 'opt' | 'vec'; of: DataType }
  | { kind: 'record' | 'variant'; fields: Array<[number, DataType]> }
  | { kind: 'func' | 'service' };

const MAX_DEPTH = 120;
const MAX_VALUES = 500_000;

class Decoder {
  readonly table: TableEntry[] = [];
  private values = 0;
  readonly r: Reader;
  readonly names: Map<number, string>;
  constructor(r: Reader, names: Map<number, string>) {
    this.r = r;
    this.names = names;
  }

  type(): DataType {
    const t = this.r.sleb();
    if (t < -24n || t > 1_000_000n) throw new Error(`unknown type ${t}`);
    return Number(t);
  }

  readTable(): void {
    const n = this.r.count();
    for (let i = 0; i < n; i++) {
      const op = this.r.sleb();
      if (op === -18n || op === -19n) this.table.push({ kind: op === -18n ? 'opt' : 'vec', of: this.type() });
      else if (op === -20n || op === -21n) {
        const count = this.r.count();
        const fields: Array<[number, DataType]> = [];
        for (let j = 0; j < count; j++) {
          const id = this.r.uleb();
          if (id > 0xffffffffn) throw new Error('a field id is out of range');
          fields.push([Number(id), this.type()]);
        }
        this.table.push({ kind: op === -20n ? 'record' : 'variant', fields });
      } else if (op === -22n) {
        for (let k = 0; k < 2; k++) {
          const m = this.r.count();
          for (let j = 0; j < m; j++) this.type();
        }
        const ann = this.r.count();
        this.r.take(ann);
        this.table.push({ kind: 'func' });
      } else if (op === -23n) {
        const m = this.r.count();
        for (let j = 0; j < m; j++) {
          this.r.take(this.r.count());
          this.type();
        }
        this.table.push({ kind: 'service' });
      } else throw new Error(`unknown type opcode ${op}`);
    }
    for (const entry of this.table) {
      const refs = 'of' in entry ? [entry.of] : 'fields' in entry ? entry.fields.map((f) => f[1]) : [];
      for (const ref of refs) if (ref >= this.table.length) throw new Error('a type refers past the type table');
    }
  }

  label(id: number): string {
    return this.names.get(id) ?? String(id);
  }

  principal(): string {
    if (this.r.byte() !== 1) throw new Error('an opaque reference cannot be shown');
    return principalText(this.r.take(this.r.count()));
  }

  value(t: DataType, depth: number): string {
    if (depth > MAX_DEPTH) throw new Error('values nest too deeply');
    if (++this.values > MAX_VALUES) throw new Error('too many values');
    const r = this.r;
    const view = (n: number) => {
      const b = r.take(n);
      return new DataView(b.buffer, b.byteOffset, n);
    };
    switch (t) {
      case -1: return 'null';
      case -2: {
        const b = r.byte();
        if (b > 1) throw new Error('a bool is neither 0 nor 1');
        return b ? 'true' : 'false';
      }
      case -3: return r.uleb().toString();
      case -4: return r.sleb().toString();
      case -5: return `${r.byte()} : nat8`;
      case -6: return `${view(2).getUint16(0, true)} : nat16`;
      case -7: return `${view(4).getUint32(0, true)} : nat32`;
      case -8: return `${view(8).getBigUint64(0, true)} : nat64`;
      case -9: return `${view(1).getInt8(0)} : int8`;
      case -10: return `${view(2).getInt16(0, true)} : int16`;
      case -11: return `${view(4).getInt32(0, true)} : int32`;
      case -12: return `${view(8).getBigInt64(0, true)} : int64`;
      case -13: return `${view(4).getFloat32(0, true)} : float32`;
      case -14: return `${view(8).getFloat64(0, true)} : float64`;
      case -15: return quoteText(new TextDecoder('utf-8', { fatal: true }).decode(r.take(r.count())));
      case -16: return 'null';
      case -17: throw new Error('a value of type empty');
      case -24: return `principal ${quoteText(this.principal())}`;
    }
    const entry = this.table[t];
    if (!entry) throw new Error(`unknown type ${t}`);
    switch (entry.kind) {
      case 'opt': {
        const flag = r.byte();
        if (flag === 0) return 'null';
        if (flag !== 1) throw new Error('an opt flag is neither 0 nor 1');
        return `opt ${this.value(entry.of, depth + 1)}`;
      }
      case 'vec': {
        const n = r.count();
        if (entry.of === -5) return quoteBlob(r.take(n));
        const items: string[] = [];
        for (let i = 0; i < n; i++) items.push(this.value(entry.of, depth + 1));
        return items.length ? `vec { ${items.join('; ')} }` : 'vec {}';
      }
      case 'record': {
        const tuple = entry.fields.every(([id], i) => id === i);
        const parts = entry.fields.map(([id, ft]) => {
          const v = this.value(ft, depth + 1);
          return tuple ? v : `${this.label(id)} = ${v}`;
        });
        return parts.length ? `record { ${parts.join('; ')} }` : 'record {}';
      }
      case 'variant': {
        const idx = r.count();
        const field = entry.fields[idx];
        if (!field) throw new Error('a variant index is out of range');
        const [id, ft] = field;
        if (ft === -1) return `variant { ${this.label(id)} }`;
        return `variant { ${this.label(id)} = ${this.value(ft, depth + 1)} }`;
      }
      case 'func': {
        if (r.byte() !== 1) throw new Error('an opaque reference cannot be shown');
        const service = this.principal();
        const method = new TextDecoder('utf-8', { fatal: true }).decode(r.take(r.count()));
        return `func ${quoteText(service)}.${quoteText(method)}`;
      }
      case 'service':
        return `service ${quoteText(this.principal())}`;
    }
  }
}

function labelMap(extra: readonly string[]): Map<number, string> {
  const m = new Map<number, string>();
  for (const name of [...CANDID_LABELS, ...extra]) m.set(candidLabelHash(name), name);
  return m;
}

/**
 * Read `input` (bytes, or hex) as a Candid message. Never throws: bytes that are
 * not Candid come back with `text: null` and the reason, and always with their hex.
 */
export function decodeCandid(input: Uint8Array | string | null | undefined, extraLabels: readonly string[] = []): DecodedArg {
  const bytes = typeof input === 'string' ? hexToBytes(input) : input ?? new Uint8Array();
  if (!bytes) {
    const s = String(input);
    return { size: 0, empty: false, hex: s, text: null, error: 'not hex' };
  }
  const hex = bytesToHex(bytes);
  if (bytes.length === 0) return { size: 0, empty: true, hex, text: '' };
  try {
    const r = new Reader(bytes);
    const magic = r.take(4);
    if (magic[0] !== 0x44 || magic[1] !== 0x49 || magic[2] !== 0x44 || magic[3] !== 0x4c) {
      throw new Error('it does not start with DIDL');
    }
    const d = new Decoder(r, labelMap(extraLabels));
    d.readTable();
    const n = r.count();
    const types: DataType[] = [];
    for (let i = 0; i < n; i++) {
      const t = d.type();
      if (t >= d.table.length) throw new Error('an argument type refers past the type table');
      types.push(t);
    }
    const values = types.map((t) => d.value(t, 0));
    if (r.pos !== bytes.length) throw new Error(`${bytes.length - r.pos} bytes follow the message`);
    return { size: bytes.length, empty: types.length === 0, hex, text: `(${values.join(', ')})` };
  } catch (e) {
    return { size: bytes.length, empty: false, hex, text: null, error: e instanceof Error ? e.message : String(e) };
  }
}
